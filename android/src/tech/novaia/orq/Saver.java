package tech.novaia.orq;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;

import tech.novaia.orq.core.B64;
import tech.novaia.orq.core.FileNames;
import tech.novaia.orq.core.Native;

/**
 * Saves a file the client already opened (decrypted, in the page's memory) where the person can find
 * it: `Descargas/orq`, through MediaStore, which needs no permission for the app's own files. On
 * Android 9, which has no such collection, into the app's own folder on shared storage.
 *
 * The file arrives in pieces of base64 because that is what crosses the bridge. Nothing saved is ever
 * run or installed: the most the app does is ask Android who can show it, and only for the kinds of
 * file a viewer shows.
 */
final class Saver {
    interface Done {
        void done(Map<String, Object> detail);
    }

    private static final int AT_ONCE = 3;
    private static final long IDLE_MS = 5 * 60_000;
    private static final String FOLDER = "orq";

    private static final class Saving {
        String name;
        String type;      // what to offer «Abrir con» with, or null
        Uri uri;
        File file;        // Android 9 only
        OutputStream out;
        long bytes;
        long touched;
    }

    private final Activity activity;
    private final Map<String, Saving> open = new HashMap<>();

    Saver(Activity activity) {
        this.activity = activity;
    }

    /** `save(id, name, mime)`. False (and an event with the reason) if it could not start. */
    synchronized boolean begin(String id, String name, String mime, Done done) {
        if (!Native.isId(id)) return false;
        long now = SystemClock.elapsedRealtime();
        for (String other : new ArrayList<>(open.keySet())) {
            Saving stale = open.get(other);
            if (other.equals(id) || now - stale.touched > IDLE_MS) abandon(other);
        }
        if (open.size() >= AT_ONCE) {
            done.done(Native.fail(id, "busy", activity.getString(R.string.save_busy)));
            return false;
        }
        Saving saving = new Saving();
        saving.name = FileNames.clean(name);
        saving.type = FileNames.viewable(saving.name, mime);
        saving.touched = now;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                ContentResolver resolver = activity.getContentResolver();
                ContentValues values = new ContentValues();
                // no MIME_TYPE on purpose: given one that does not match the extension, MediaStore renames the file
                values.put(MediaStore.MediaColumns.DISPLAY_NAME, saving.name);
                values.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/" + FOLDER);
                values.put(MediaStore.MediaColumns.IS_PENDING, 1);
                saving.uri = resolver.insert(MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), values);
                if (saving.uri == null) throw new IOException("no row");
                saving.out = resolver.openOutputStream(saving.uri);
                if (saving.out == null) throw new IOException("no stream");
            } else {
                File folder = activity.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                if (folder == null || (!folder.isDirectory() && !folder.mkdirs())) throw new IOException("no folder");
                File file = new File(folder, saving.name);
                for (int n = 2; file.exists() && n < 1000; n++) file = new File(folder, FileNames.numbered(saving.name, n));
                if (!file.createNewFile()) throw new IOException("taken");
                saving.file = file;
                saving.name = file.getName();
                saving.uri = FilesProvider.uriFor(activity, saving.name);
                saving.out = new FileOutputStream(file);
            }
        } catch (IOException | RuntimeException e) {
            discard(saving);
            done.done(Native.fail(id, "failed", activity.getString(R.string.save_failed)));
            return false;
        }
        open.put(id, saving);
        return true;
    }

    /** `saveChunk(id, base64)`. The call returns when the piece is written: the page cannot outrun the disk. */
    synchronized boolean chunk(String id, String base64, Done done) {
        Saving saving = id == null ? null : open.get(id);
        if (saving == null) return false; // never started, or already failed and said so
        byte[] bytes = B64.any(base64);
        String problem = null;
        String code = "failed";
        if (bytes == null) {
            problem = activity.getString(R.string.save_failed);
        } else if (saving.bytes + bytes.length > FileNames.MAX_BYTES) {
            problem = activity.getString(R.string.save_too_large);
            code = "too_large";
        } else {
            try {
                saving.out.write(bytes);
                saving.bytes += bytes.length;
                saving.touched = SystemClock.elapsedRealtime();
            } catch (IOException | RuntimeException e) {
                problem = activity.getString(R.string.save_failed);
            }
        }
        if (problem == null) return true;
        abandon(id);
        done.done(Native.fail(id, code, problem));
        return false;
    }

    /** `saveEnd(id)`: the file is whole. Publishes it, tells the page and offers to open it. */
    synchronized void end(String id, Done done) {
        Saving saving = id == null ? null : open.remove(id);
        if (saving == null) {
            if (Native.isId(id)) done.done(Native.fail(id, "failed", activity.getString(R.string.save_failed)));
            return;
        }
        try {
            saving.out.flush();
            saving.out.close();
            saving.out = null;
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues values = new ContentValues();
                values.put(MediaStore.MediaColumns.IS_PENDING, 0);
                activity.getContentResolver().update(saving.uri, values, null, null);
                String shown = displayName(saving.uri); // MediaStore adds " (1)" when the name is taken
                if (shown != null) saving.name = shown;
            }
        } catch (IOException | RuntimeException e) {
            discard(saving);
            done.done(Native.fail(id, "failed", activity.getString(R.string.save_failed)));
            return;
        }
        Map<String, Object> detail = Native.ok(id);
        detail.put("name", saving.name);
        detail.put("bytes", saving.bytes);
        done.done(detail);
        Uri uri = saving.uri;
        String type = saving.type;
        String name = saving.name;
        activity.runOnUiThread(() -> offer(uri, type, name));
    }

    /** The activity is going away, or the person forgot the relay: half-written files are not left behind. */
    synchronized void abandonAll() {
        for (String id : new ArrayList<>(open.keySet())) abandon(id);
    }

    private void abandon(String id) {
        Saving saving = open.remove(id);
        if (saving != null) discard(saving);
    }

    private void discard(Saving saving) {
        try {
            if (saving.out != null) saving.out.close();
        } catch (IOException | RuntimeException e) {
            // it is being thrown away
        }
        try {
            if (saving.file != null) saving.file.delete();
            else if (saving.uri != null) activity.getContentResolver().delete(saving.uri, null, null);
        } catch (RuntimeException e) {
            // a pending row nobody finishes is cleaned by MediaStore itself after a week
        }
    }

    private String displayName(Uri uri) {
        try (Cursor cursor = activity.getContentResolver().query(uri, new String[] {MediaStore.MediaColumns.DISPLAY_NAME}, null, null, null)) {
            return cursor != null && cursor.moveToFirst() ? cursor.getString(0) : null;
        } catch (RuntimeException e) {
            return null;
        }
    }

    /** Main thread. Says where it is and, for what a viewer can show, lets the person pick the viewer. */
    private void offer(Uri uri, String type, String name) {
        if (activity.isFinishing() || activity.isDestroyed()) return;
        int where = Build.VERSION.SDK_INT >= 29 ? R.string.saved_downloads : R.string.saved_private;
        Toast.makeText(activity, activity.getString(where, name), Toast.LENGTH_LONG).show();
        if (type == null) return;
        try {
            Intent view = new Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, type)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            activity.startActivity(Intent.createChooser(view, activity.getString(R.string.open_with)));
        } catch (RuntimeException e) {
            // nothing on the phone shows that kind of file: it is saved all the same
        }
    }
}
