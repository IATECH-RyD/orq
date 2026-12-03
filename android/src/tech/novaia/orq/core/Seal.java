package tech.novaia.orq.core;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * The secrets and envelopes of docs/protocolo-rc.md §2, as far as the app needs them natively: what
 * the notice service derives from the pairing secret and how it opens what the computer sealed.
 * Everything else (orders, cards, files) is done by the web client with WebCrypto.
 */
public final class Seal {
    private Seal() {}

    private static final int NONCE = 12;
    private static final int TAG = 16;

    public static byte[] hmac(byte[] key, String label) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(label.getBytes(StandardCharsets.UTF_8));
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e); // every Android and every JDK has HMAC-SHA256
        }
    }

    /** `A`: the phone's credential for the relay, as it travels (43 characters). */
    public static String auth(byte[] secret) {
        return B64.url(hmac(secret, "orq-rc-1 relay"));
    }

    /** `E`: the phone's own AES-256 key; it opens the house key. */
    public static byte[] sealKey(byte[] secret) {
        return hmac(secret, "orq-rc-2 seal");
    }

    /** `CK`: the key of everything the computer sends during one boot of a session. */
    public static byte[] bootKey(byte[] house, String boot) {
        return hmac(house, "orq-rc-2 boot\n" + boot);
    }

    public static String wrapAad(String pc, String dev, String kid) {
        return "orq-rc-2 wrap\n" + pc + "\n" + dev + "\n" + kid;
    }

    /** `k` is `<kid>.<boot>`, as it comes outside the envelope. */
    public static String msgAad(String sid, String k) {
        return "orq-rc-2 msg\n" + sid + "\n" + k;
    }

    /** Opens `base64url(nonce || ciphertext || tag)`. Throws if it is not that, or `aad` or key differ. */
    public static byte[] open(byte[] key, String envelope, String aad) throws GeneralSecurityException {
        byte[] raw = B64.fromUrl(envelope);
        if (raw == null || raw.length < NONCE + TAG) throw new GeneralSecurityException("not an envelope");
        if (key == null || key.length != 32) throw new GeneralSecurityException("not a key");
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(TAG * 8, raw, 0, NONCE));
        cipher.updateAAD(aad.getBytes(StandardCharsets.UTF_8));
        return cipher.doFinal(raw, NONCE, raw.length - NONCE);
    }

    /** The other direction, with the nonce given: for the tests, which compare against known answers. */
    public static String seal(byte[] key, byte[] nonce, byte[] clear, String aad) throws GeneralSecurityException {
        if (nonce.length != NONCE) throw new GeneralSecurityException("nonce");
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(TAG * 8, nonce));
        cipher.updateAAD(aad.getBytes(StandardCharsets.UTF_8));
        byte[] sealed = cipher.doFinal(clear);
        byte[] out = Arrays.copyOf(nonce, NONCE + sealed.length);
        System.arraycopy(sealed, 0, out, NONCE, sealed.length);
        return B64.url(out);
    }

    /**
     * The counter of a computer's envelope: its nonce is four zero bytes and eight of counter
     * (big-endian). -1 if the envelope does not have that shape.
     */
    public static long counter(String envelope) {
        byte[] raw = B64.fromUrl(envelope);
        if (raw == null || raw.length < NONCE + TAG) return -1;
        for (int i = 0; i < 4; i++) if (raw[i] != 0) return -1;
        long n = 0;
        for (int i = 4; i < NONCE; i++) n = (n << 8) | (raw[i] & 0xff);
        return n < 0 ? -1 : n;
    }
}
