package tech.novaia.orq;

import android.net.Uri;
import android.webkit.JavascriptInterface;

import java.util.LinkedHashMap;
import java.util.Map;

import tech.novaia.orq.core.Json;
import tech.novaia.orq.core.Native;

/**
 * `window.OrqNative`: what the web client can ask of the app (docs/protocolo-rc.md §11). The names
 * and the shapes are the contract's; the client is written against the same table.
 *
 * Every method returns at once. What takes time answers later with an `orq-native` event on `window`
 * whose `detail` carries the `id` of the request.
 *
 * Android calls these on a thread of its own, and offers the object to every frame of the view. So
 * each method first checks that the view is showing the paired relay's origin (the only page the view
 * ever loads, and one that comes from inside the APK), and whatever touches the screen is handed to
 * the main thread.
 */
final class Bridge {
    private final MainActivity app;
    private final Store store;
    private final Door door;
    private final Saver saver;
    private final Dictation dictation;

    Bridge(MainActivity app, Store store, Door door, Saver saver, Dictation dictation) {
        this.app = app;
        this.store = store;
        this.door = door;
        this.saver = saver;
        this.dictation = dictation;
    }

    /** `{"app": true, "code": 3, "name": "0.3.0", "biometric": "strong"|"weak"|"none"}`, as JSON. */
    @JavascriptInterface
    public String info() {
        if (!app.trusted()) return "{}";
        Map<String, Object> info = new LinkedHashMap<>();
        info.put("app", Boolean.TRUE);
        info.put("code", app.versionCode());
        info.put("name", app.versionName());
        info.put("biometric", Door.biometric(app));
        // beyond the contract's table, for the client's wording: whether the phone has a screen lock, and
        // whether the door takes it (Android 11+) or only a fingerprint (Android 9 and 10)
        info.put("lock", Door.locked(app));
        info.put("credential", android.os.Build.VERSION.SDK_INT >= 30);
        // the phone's own speech recognition: "device" (on the phone), "online" or "none"
        info.put("dictation", Dictation.kind(app));
        return Json.write(info);
    }

    /** Event: `{id, ok, kind: "app", key_id, spki, sig}` or `{id, ok: false, kind: "app", code, error}`. */
    @JavascriptInterface
    public void door(String id, String mode, String rp, String challenge) {
        if (!app.trusted() || !Native.isId(id)) return;
        door.run(id, mode, rp, challenge, app::emit);
    }

    /** Keeps `D` and `S` for the notice service. True if kept. */
    @JavascriptInterface
    public boolean keep(String dev, String secret) {
        if (!app.trusted()) return false;
        boolean kept = store.keep(dev, secret);
        if (kept) app.runOnUiThread(app::credentialsChanged);
        return kept;
    }

    /** The door's pass, for the notices' buttons (`until`: seconds since 1970). "" when the door is off. */
    @JavascriptInterface
    public boolean keepPass(String pass, double until) {
        return app.trusted() && store.keepPass(pass, (long) until);
    }

    /** «Olvidar»: the pairing, the door key and everything the view stored. The app goes back to its first screen. */
    @JavascriptInterface
    public void forget() {
        if (!app.trusted()) return;
        app.runOnUiThread(app::forget);
    }

    /** Turns the notice service on or off. Event, when it is settled: `{id: "notices", ok, on, error}`. */
    @JavascriptInterface
    public void notices(boolean on) {
        if (!app.trusted()) return;
        app.runOnUiThread(() -> app.notices(on));
    }

    @JavascriptInterface
    public boolean noticesOn() {
        return app.trusted() && app.noticesOn();
    }

    /** «Permitir capturas»: lets the phone take screenshots and record the screen of the app, or stops it. */
    @JavascriptInterface
    public void capture(boolean on) {
        if (!app.trusted()) return;
        app.runOnUiThread(() -> app.capture(on));
    }

    @JavascriptInterface
    public boolean captureOn() {
        return app.trusted() && app.captureOn();
    }

    /** Starts a file. Then `saveChunk` as many times as it takes, then `saveEnd`. Event at the end: `{id, ok, error}`. */
    @JavascriptInterface
    public boolean save(String id, String name, String mime) {
        return app.trusted() && saver.begin(id, name, mime, app::emit);
    }

    @JavascriptInterface
    public boolean saveChunk(String id, String base64) {
        return app.trusted() && saver.chunk(id, base64, app::emit);
    }

    @JavascriptInterface
    public void saveEnd(String id) {
        if (!app.trusted()) return;
        saver.end(id, app::emit);
    }

    /** Dictation with the phone's recognition (Dictation.java). Events `{id, kind: "dictation", ...}`. */
    @JavascriptInterface
    public void dictate(String id) {
        if (!app.trusted() || !Native.isId(id)) return;
        app.runOnUiThread(() -> dictation.start(id, app::emit));
    }

    /** Ends the dictation: what was heard comes as the final text. */
    @JavascriptInterface
    public void dictateStop() {
        if (!app.trusted()) return;
        app.runOnUiThread(dictation::stop);
    }

    /** Drops the dictation without a word. */
    @JavascriptInterface
    public void dictateCancel() {
        if (!app.trusted()) return;
        app.runOnUiThread(dictation::cancel);
    }

    /** Opens an `https` link outside the app, in the phone's browser. */
    @JavascriptInterface
    public void open(String url) {
        if (!app.trusted() || url == null || url.length() > 4096) return;
        Uri uri;
        try {
            // a path of the relay itself, as the contract writes the update (`open` of `/app/orq.apk`)
            String relay = app.relay();
            boolean path = url.startsWith("/") && !url.startsWith("//") && url.indexOf('\\') < 0;
            uri = Uri.parse(path && relay != null ? relay + url : url);
        } catch (RuntimeException e) {
            return;
        }
        if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null || uri.getHost().isEmpty()) return;
        app.runOnUiThread(() -> app.openOutside(uri));
    }
}
