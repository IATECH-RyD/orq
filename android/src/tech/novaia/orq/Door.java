package tech.novaia.orq;

import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Context;
import android.content.pm.PackageManager;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.SystemClock;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyPermanentlyInvalidatedException;
import android.security.keystore.KeyProperties;

import java.security.GeneralSecurityException;
import java.security.Key;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.ProviderException;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import java.util.Collections;
import java.util.Map;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

import tech.novaia.orq.core.B64;
import tech.novaia.orq.core.Native;

/**
 * The door, `app` kind (docs/protocolo-rc.md §10): proof that whoever enters holds this phone and can
 * unlock it.
 *
 * The key is a P-256 pair made inside the Android Keystore (in StrongBox, the separate security chip,
 * when the phone has one). The private half cannot be read or copied by anybody, this app included,
 * and the Keystore lets it sign once, and only right after the person passes the system's own prompt:
 *
 * - Android 11+: a strong biometric (class 3) or the phone's PIN, pattern or password;
 * - Android 9 and 10: a strong biometric only. There the system cannot tie the PIN to one signature,
 *   and a new fingerprint added to the phone makes the key useless, so that a fingerprint enrolled by
 *   somebody else opens nothing.
 *
 * What is signed is `"orq-door-1\n" + mode + "\n" + rp + "\n" + challenge`, with ECDSA and SHA-256.
 */
final class Door {
    interface Done {
        void done(Map<String, Object> detail);
    }

    private static final String KEYSTORE = "AndroidKeyStore";
    private static final String PREFIX = "orq.door.";
    /** The relay waits 120 s for the answer to a challenge: a prompt older than that is abandoned. */
    private static final long STALE_MS = 125_000;

    private final Activity activity;
    private final Store store;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();

    private final Object lock = new Object();
    private AtomicBoolean current;       // the request in course, false until it is answered
    private CancellationSignal prompt;
    private long since;

    Door(Activity activity, Store store) {
        this.activity = activity;
        this.store = store;
    }

    // ---- what the phone can do ----------------------------------------------------------------------

    /** `strong`, `weak` or `none`: the best biometric enrolled, as the bridge's `info()` reports it. */
    @SuppressWarnings("deprecation")
    static String biometric(Context context) {
        try {
            if (Build.VERSION.SDK_INT >= 30) {
                BiometricManager manager = context.getSystemService(BiometricManager.class);
                if (manager == null) return "none";
                if (manager.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG) == BiometricManager.BIOMETRIC_SUCCESS) return "strong";
                if (manager.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_WEAK) == BiometricManager.BIOMETRIC_SUCCESS) return "weak";
                return "none";
            }
            boolean fingerprint = false;
            android.hardware.fingerprint.FingerprintManager fingers = context.getSystemService(android.hardware.fingerprint.FingerprintManager.class);
            if (fingers != null) fingerprint = fingers.isHardwareDetected() && fingers.hasEnrolledFingerprints();
            if (fingerprint) return "strong";
            if (Build.VERSION.SDK_INT == 29) {
                // Android 10 says whether something is enrolled, not how strong: without a fingerprint, call it weak
                BiometricManager manager = context.getSystemService(BiometricManager.class);
                if (manager != null && manager.canAuthenticate() == BiometricManager.BIOMETRIC_SUCCESS) return "weak";
            }
            return "none";
        } catch (RuntimeException e) {
            return "none";
        }
    }

    /** Whether the phone has a PIN, a pattern or a password. */
    static boolean locked(Context context) {
        KeyguardManager keyguard = context.getSystemService(KeyguardManager.class);
        return keyguard != null && keyguard.isDeviceSecure();
    }

    /** Whether the door can work on this phone as it is set up now. */
    static boolean possible(Context context) {
        if (!locked(context)) return false;
        return Build.VERSION.SDK_INT >= 30 || "strong".equals(biometric(context));
    }

    // ---- a request ----------------------------------------------------------------------------------

    /** From any thread. `done` is called once, on whatever thread it happens. */
    void run(String id, String mode, String rp, String challenge, Done done) {
        if (!Native.isDoorMode(mode) || !Native.isRp(rp) || !Native.isChallenge(challenge)) {
            done.done(fail(id, "bad_request", activity.getString(R.string.door_bad_request)));
            return;
        }
        AtomicBoolean mine = new AtomicBoolean(false);
        synchronized (lock) {
            if (current != null && !current.get()) {
                if (SystemClock.elapsedRealtime() - since < STALE_MS) {
                    done.done(fail(id, "busy", activity.getString(R.string.door_busy)));
                    return;
                }
                if (prompt != null) prompt.cancel();
            }
            current = mine;
            prompt = null;
            since = SystemClock.elapsedRealtime();
        }
        Done once = detail -> {
            if (mine.compareAndSet(false, true)) done.done(detail);
        };
        worker.execute(() -> prepare(id, mode, rp, challenge, mine, once));
    }

    private void prepare(String id, String mode, String rp, String challenge, AtomicBoolean mine, Done done) {
        boolean register = mode.equals("register");
        String keyId = null;
        boolean created = false;
        try {
            byte[] message = Native.doorMessage(mode, rp, challenge);
            if (!locked(activity)) {
                done.done(fail(id, "no_lock", activity.getString(R.string.door_no_lock)));
                return;
            }
            PrivateKey key;
            String spki = null;
            if (register) {
                keyId = newId();
                KeyPair pair = generate(PREFIX + keyId);
                created = true;
                key = pair.getPrivate();
                spki = B64.url(pair.getPublic().getEncoded()); // X.509 SubjectPublicKeyInfo, DER
            } else {
                keyId = store.door();
                key = keyId == null ? null : load(PREFIX + keyId);
                if (key == null) {
                    store.setDoor(null);
                    done.done(fail(id, "no_key", activity.getString(R.string.door_no_key)));
                    return;
                }
            }
            Signature signature = Signature.getInstance("SHA256withECDSA");
            signature.initSign(key); // opens the operation in the Keystore; it will not sign until the prompt is passed
            String finalKeyId = keyId;
            String finalSpki = spki;
            activity.runOnUiThread(() -> ask(id, register, finalKeyId, finalSpki, signature, message, mine, done));
        } catch (KeyPermanentlyInvalidatedException e) {
            // Android 9 and 10: the fingerprints of the phone changed since the key was made
            delete(PREFIX + keyId);
            store.setDoor(null);
            done.done(fail(id, "invalidated", activity.getString(R.string.door_invalidated)));
        } catch (GeneralSecurityException | RuntimeException e) {
            if (created) delete(PREFIX + keyId);
            if (Build.VERSION.SDK_INT < 30 && !"strong".equals(biometric(activity))) {
                // Android 9 and 10 do not make this kind of key without a fingerprint enrolled
                done.done(fail(id, "no_biometrics", activity.getString(R.string.door_no_biometrics)));
            } else {
                done.done(fail(id, "failed", activity.getString(R.string.door_failed)));
            }
        }
    }

    /** Main thread: the system's prompt. */
    private void ask(String id, boolean register, String keyId, String spki, Signature signature, byte[] message, AtomicBoolean mine, Done done) {
        Done failed = detail -> {
            if (register) worker.execute(() -> delete(PREFIX + keyId)); // a key nobody confirmed is not kept
            done.done(detail);
        };
        if (mine.get() || activity.isFinishing() || activity.isDestroyed()) {
            failed.done(fail(id, "canceled", activity.getString(R.string.door_canceled)));
            return;
        }
        try {
            Executor executor = activity.getMainExecutor();
            BiometricPrompt.Builder builder = new BiometricPrompt.Builder(activity)
                .setTitle(activity.getString(R.string.door_title))
                .setDescription(activity.getString(R.string.door_text));
            String relay = store.relay();
            if (relay != null) builder.setSubtitle(relay.substring("https://".length()));
            if (Build.VERSION.SDK_INT >= 30) {
                // the phone's own lock is offered by the system as the way out; no button of ours is allowed with it
                builder.setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG | BiometricManager.Authenticators.DEVICE_CREDENTIAL);
            } else {
                builder.setNegativeButton(activity.getString(R.string.cancel), executor,
                    (dialog, which) -> failed.done(fail(id, "canceled", activity.getString(R.string.door_canceled))));
            }
            CancellationSignal signal = new CancellationSignal();
            synchronized (lock) {
                if (current == mine) prompt = signal;
            }
            builder.build().authenticate(new BiometricPrompt.CryptoObject(signature), signal, executor, new BiometricPrompt.AuthenticationCallback() {
                @Override
                public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                    worker.execute(() -> sign(id, register, keyId, spki, signature, message, done, failed));
                }

                @Override
                public void onAuthenticationError(int code, CharSequence text) {
                    failed.done(error(id, code, text));
                }
                // onAuthenticationFailed: a finger that was not recognized; the prompt stays and says so itself
            });
        } catch (RuntimeException e) {
            failed.done(fail(id, "failed", activity.getString(R.string.door_failed)));
        }
    }

    private void sign(String id, boolean register, String keyId, String spki, Signature signature, byte[] message, Done done, Done failed) {
        try {
            signature.update(message);
            byte[] der = signature.sign(); // ECDSA signature in DER, as the relay expects it
            if (register) {
                store.setDoor(keyId);
                deleteOthers(PREFIX + keyId);
            }
            Map<String, Object> detail = Native.ok(id);
            detail.put("kind", "app");
            detail.put("key_id", keyId);
            if (spki != null) detail.put("spki", spki);
            detail.put("sig", B64.url(der));
            done.done(detail);
        } catch (GeneralSecurityException | RuntimeException e) {
            failed.done(fail(id, "failed", activity.getString(R.string.door_failed)));
        }
    }

    private Map<String, Object> error(String id, int code, CharSequence text) {
        switch (code) {
            case BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED:
            case BiometricPrompt.BIOMETRIC_ERROR_CANCELED:
                return fail(id, "canceled", activity.getString(R.string.door_canceled));
            case BiometricPrompt.BIOMETRIC_ERROR_TIMEOUT:
                return fail(id, "timeout", activity.getString(R.string.door_timeout));
            case BiometricPrompt.BIOMETRIC_ERROR_LOCKOUT:
                return fail(id, "lockout", activity.getString(R.string.door_lockout));
            case BiometricPrompt.BIOMETRIC_ERROR_LOCKOUT_PERMANENT:
                return fail(id, "lockout", activity.getString(R.string.door_lockout_permanent));
            case BiometricPrompt.BIOMETRIC_ERROR_NO_BIOMETRICS:
                return fail(id, "no_biometrics", activity.getString(R.string.door_no_biometrics));
            case 14: // BIOMETRIC_ERROR_NO_DEVICE_CREDENTIAL (Android 10+)
                return fail(id, "no_lock", activity.getString(R.string.door_no_lock));
            case BiometricPrompt.BIOMETRIC_ERROR_HW_UNAVAILABLE:
            case BiometricPrompt.BIOMETRIC_ERROR_HW_NOT_PRESENT:
                return fail(id, "unavailable", activity.getString(R.string.door_unavailable));
            default:
                return fail(id, "failed", text == null || text.length() == 0 ? activity.getString(R.string.door_failed) : text.toString());
        }
    }

    private static Map<String, Object> fail(String id, String code, String text) {
        Map<String, Object> detail = Native.fail(id, code, text);
        detail.put("kind", "app");
        return detail;
    }

    // ---- the key ------------------------------------------------------------------------------------

    private static String newId() {
        byte[] random = new byte[8];
        new SecureRandom().nextBytes(random);
        return B64.hex(random);
    }

    private KeyPair generate(String alias) throws GeneralSecurityException {
        if (activity.getPackageManager().hasSystemFeature(PackageManager.FEATURE_STRONGBOX_KEYSTORE)) {
            try {
                return generate(alias, true);
            } catch (GeneralSecurityException | ProviderException e) {
                delete(alias); // StrongBox said no (StrongBoxUnavailableException, or it does not do this): the main Keystore
            }
        }
        return generate(alias, false);
    }

    @SuppressWarnings("deprecation") // the Android 9 and 10 way of saying "every use"
    private static KeyPair generate(String alias, boolean strongBox) throws GeneralSecurityException {
        KeyGenParameterSpec.Builder spec = new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(true)
            .setInvalidatedByBiometricEnrollment(true)
            .setIsStrongBoxBacked(strongBox);
        if (Build.VERSION.SDK_INT >= 30) {
            // 0 seconds: an authentication is good for one signature, the one the prompt was shown for
            spec.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG | KeyProperties.AUTH_DEVICE_CREDENTIAL);
        } else {
            spec.setUserAuthenticationValidityDurationSeconds(-1); // the same, as Android 9 and 10 say it: biometric, every use
        }
        KeyPairGenerator generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, KEYSTORE);
        generator.initialize(spec.build());
        return generator.generateKeyPair();
    }

    private static KeyStore keys() throws GeneralSecurityException {
        KeyStore keys = KeyStore.getInstance(KEYSTORE);
        try {
            keys.load(null);
        } catch (java.io.IOException e) {
            throw new GeneralSecurityException(e);
        }
        return keys;
    }

    private static PrivateKey load(String alias) throws GeneralSecurityException {
        Key key = keys().getKey(alias, null);
        return key instanceof PrivateKey ? (PrivateKey) key : null;
    }

    private static void delete(String alias) {
        try {
            keys().deleteEntry(alias);
        } catch (GeneralSecurityException | RuntimeException e) {
            // nothing to delete
        }
    }

    private static void deleteOthers(String keep) {
        try {
            KeyStore keys = keys();
            for (String alias : Collections.list(keys.aliases())) {
                if (alias.startsWith(PREFIX) && !alias.equals(keep)) keys.deleteEntry(alias);
            }
        } catch (GeneralSecurityException | RuntimeException e) {
            // an old key that stays opens nothing: the relay only knows the current one
        }
    }

    /** «Olvidar»: no door key is left in the phone. */
    void forget() {
        cancel();
        worker.execute(() -> deleteOthers(""));
    }

    /** The activity is going away: an open prompt has nobody to answer to. */
    void cancel() {
        synchronized (lock) {
            if (prompt != null) prompt.cancel();
            prompt = null;
        }
    }
}
