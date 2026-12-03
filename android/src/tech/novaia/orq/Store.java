package tech.novaia.orq;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

import tech.novaia.orq.core.B64;
import tech.novaia.orq.core.Link;

/**
 * What the app remembers outside the web view: which relay it trusts, whether the notices are on,
 * whether screenshots are allowed,
 * which door key is the current one, and the phone's identifier and pairing secret for the notice
 * service.
 *
 * `D` and `S` are kept closed with an AES-256-GCM key that lives in the Android Keystore and never
 * leaves it. That key asks for no fingerprint: the service has to use it with the screen off. What it
 * buys is that a copy of the app's files, without the phone's hardware, opens nothing.
 */
final class Store {
    private static final String FILE = "orq";
    private static final String RELAY = "relay";
    private static final String DEV = "dev";
    private static final String SECRET = "secret";
    private static final String NOTICES = "notices";
    private static final String DOOR = "door";
    private static final String WIPE = "wipe";
    private static final String CAPTURE = "capture";
    private static final String PASS = "pass";
    private static final String PASS_UNTIL = "pass_until";
    private static final String LAST_N = "last_n";

    private static final String KEYSTORE = "AndroidKeyStore";
    private static final String VAULT = "orq.vault";

    private final SharedPreferences prefs;

    Store(Context context) {
        prefs = context.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    /** The relay's origin (`https://host[:port]`), or null while the phone is not paired. */
    String relay() {
        String stored = prefs.getString(RELAY, null);
        // what is stored was checked when it was stored; checked again, a damaged file cannot point the view elsewhere
        return stored != null && stored.equals(Link.originOf(stored)) ? stored : null;
    }

    void setRelay(String origin) {
        prefs.edit().putString(RELAY, origin).apply();
    }

    boolean notices() {
        return prefs.getBoolean(NOTICES, false);
    }

    void setNotices(boolean on) {
        prefs.edit().putBoolean(NOTICES, on).apply();
    }

    /** Whether the person allowed screenshots and screen recordings of the app. Off unless they turn it on. */
    boolean capture() {
        return prefs.getBoolean(CAPTURE, false);
    }

    void setCapture(boolean on) {
        prefs.edit().putBoolean(CAPTURE, on).apply();
    }

    /** The identifier of the current door key (16 hexadecimals), or null. */
    String door() {
        String id = prefs.getString(DOOR, null);
        return B64.isHex(id, 16) ? id : null;
    }

    void setDoor(String id) {
        if (id == null) prefs.edit().remove(DOOR).apply();
        else prefs.edit().putString(DOOR, id).apply();
    }

    /** Set by «Olvidar»: the web view's folder is removed the next time the app starts unpaired. */
    boolean wipe() {
        return prefs.getBoolean(WIPE, false);
    }

    void setWipe(boolean pending) {
        prefs.edit().putBoolean(WIPE, pending).apply();
    }

    // ---- D and S ----------------------------------------------------------------------------------

    /** Keeps the phone's identifier and its pairing secret. False if they are not what they should be. */
    synchronized boolean keep(String dev, String secret) {
        byte[] bytes = secret == null || secret.length() != 43 ? null : B64.fromUrl(secret);
        if (!B64.isHex(dev, 12) || bytes == null || bytes.length != 32) return false;
        try {
            String closedDev = close(dev.getBytes(StandardCharsets.US_ASCII), DEV);
            String closedSecret = close(bytes, SECRET);
            return prefs.edit().putString(DEV, closedDev).putString(SECRET, closedSecret).commit();
        } catch (GeneralSecurityException | RuntimeException e) {
            return false;
        } finally {
            Arrays.fill(bytes, (byte) 0);
        }
    }

    /**
     * The door's pass (§10), which the web client hands over when it gets one: with it a notice's button
     * may order for as long as it lasts (12 h), as the open app may. Kept closed like `S`. An empty
     * `pass` (the door is off) is kept as such.
     */
    synchronized boolean keepPass(String pass, long until) {
        if (pass == null || (!pass.isEmpty() && !pass.matches("[A-Za-z0-9_-]{43}"))) return false;
        try {
            return prefs.edit().putString(PASS, close(pass.getBytes(StandardCharsets.US_ASCII), PASS)).putLong(PASS_UNTIL, until).commit();
        } catch (GeneralSecurityException | RuntimeException e) {
            return false;
        }
    }

    /** The pass while it lasts, "" if the door is off, null if there is none or it ran out. */
    synchronized String pass() {
        byte[] opened = open(prefs.getString(PASS, null), PASS);
        if (opened == null) return null;
        String pass = new String(opened, StandardCharsets.US_ASCII);
        if (pass.isEmpty()) return pass;
        return prefs.getLong(PASS_UNTIL, 0) - 60 > System.currentTimeMillis() / 1000 ? pass : null;
    }

    /** The `n` of the next order from here: the clock's milliseconds, always more than the last one. */
    synchronized long nextOrder() {
        long n = Math.max(System.currentTimeMillis(), prefs.getLong(LAST_N, 0) + 1);
        prefs.edit().putLong(LAST_N, n).commit();
        return n;
    }

    boolean hasCredentials() {
        return prefs.contains(DEV) && prefs.contains(SECRET);
    }

    /** `D`, or null if nothing is kept or it no longer opens. */
    synchronized String dev() {
        byte[] opened = open(prefs.getString(DEV, null), DEV);
        if (opened == null) return null;
        String dev = new String(opened, StandardCharsets.US_ASCII);
        return B64.isHex(dev, 12) ? dev : null;
    }

    /** `S` (32 bytes), or null. */
    synchronized byte[] secret() {
        byte[] opened = open(prefs.getString(SECRET, null), SECRET);
        return opened != null && opened.length == 32 ? opened : null;
    }

    /** «Olvidar»: nothing of the pairing is left here. The door key is deleted by {@link Door}. */
    synchronized void forget() {
        prefs.edit().clear().putBoolean(WIPE, true).commit();
        try {
            KeyStore keys = KeyStore.getInstance(KEYSTORE);
            keys.load(null);
            keys.deleteEntry(VAULT);
        } catch (Exception e) {
            // the key closes nothing any more
        }
    }

    private static SecretKey vault(boolean create) throws GeneralSecurityException {
        KeyStore keys = KeyStore.getInstance(KEYSTORE);
        try {
            keys.load(null);
        } catch (java.io.IOException e) {
            throw new GeneralSecurityException(e);
        }
        java.security.Key key = keys.getKey(VAULT, null);
        if (key instanceof SecretKey) return (SecretKey) key;
        if (!create) return null;
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE);
        generator.init(new KeyGenParameterSpec.Builder(VAULT, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build());
        return generator.generateKey();
    }

    /** base64( nonce(12) || ciphertext || tag ), bound to the name of what it is. */
    private static String close(byte[] clear, String what) throws GeneralSecurityException {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, vault(true)); // the Keystore chooses the nonce
        cipher.updateAAD(("orq " + what).getBytes(StandardCharsets.US_ASCII));
        byte[] nonce = cipher.getIV();
        byte[] sealed = cipher.doFinal(clear);
        if (nonce == null || nonce.length != 12) throw new GeneralSecurityException("nonce");
        byte[] out = Arrays.copyOf(nonce, nonce.length + sealed.length);
        System.arraycopy(sealed, 0, out, nonce.length, sealed.length);
        return Base64.encodeToString(out, Base64.NO_WRAP);
    }

    private static byte[] open(String closed, String what) {
        if (closed == null) return null;
        try {
            byte[] raw = Base64.decode(closed, Base64.NO_WRAP);
            if (raw.length < 12 + 16) return null;
            SecretKey key = vault(false);
            if (key == null) return null;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, raw, 0, 12));
            cipher.updateAAD(("orq " + what).getBytes(StandardCharsets.US_ASCII));
            return cipher.doFinal(raw, 12, raw.length - 12);
        } catch (GeneralSecurityException | RuntimeException e) {
            return null; // the phone was restored from a copy, or the Keystore lost the key: pair again
        }
    }
}
