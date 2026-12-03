package tech.novaia.orq.core;

import java.util.Base64;

/** Base64 as the protocol writes it: URL alphabet, no padding (docs/protocolo-rc.md §2). */
public final class B64 {
    private B64() {}

    public static String url(byte[] bytes) {
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }

    /** The bytes of a base64url string without padding, or null if it is anything else. */
    public static byte[] fromUrl(String text) {
        if (text == null || text.length() % 4 == 1) return null;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            boolean ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_';
            if (!ok) return null;
        }
        try {
            return Base64.getUrlDecoder().decode(text);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    /**
     * What a page hands over in pieces (`btoa`, or base64url): either alphabet, with or without
     * padding or line breaks. Null if it is not base64.
     */
    public static byte[] any(String text) {
        if (text == null) return null;
        StringBuilder clean = new StringBuilder(text.length());
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '-') c = '+';
            else if (c == '_') c = '/';
            if (c == '=' || c == '\r' || c == '\n' || c == ' ') continue;
            boolean ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '+' || c == '/';
            if (!ok) return null;
            clean.append(c);
        }
        if (clean.length() % 4 == 1) return null;
        try {
            return Base64.getDecoder().decode(clean.toString());
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    public static String hex(byte[] bytes) {
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            out[2 * i] = Character.forDigit((bytes[i] >> 4) & 15, 16);
            out[2 * i + 1] = Character.forDigit(bytes[i] & 15, 16);
        }
        return new String(out);
    }

    /** True for exactly `length` lowercase hexadecimal characters. */
    public static boolean isHex(String text, int length) {
        if (text == null || text.length() != length) return false;
        for (int i = 0; i < length; i++) {
            char c = text.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
        }
        return true;
    }
}
