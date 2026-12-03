package tech.novaia.orq.core;

import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * The words of the bridge between the web client and the app (docs/protocolo-rc.md §10, §11): what
 * the door signs and the script that hands an answer back to the page.
 */
public final class Native {
    private Native() {}

    /** The name the page sees: `window.OrqNative`. */
    public static final String OBJECT = "OrqNative";
    /** The event that carries the answer of whatever takes time. */
    public static final String EVENT = "orq-native";

    public static boolean isDoorMode(String mode) {
        return "register".equals(mode) || "assert".equals(mode);
    }

    /** The relay's name for the door: a host (it goes on a line of what is signed). */
    public static boolean isRp(String rp) {
        return rp != null && Link.isHost(rp.toLowerCase(java.util.Locale.ROOT));
    }

    /** A challenge is base64url (43 characters today); nothing else can go on its line. */
    public static boolean isChallenge(String challenge) {
        if (challenge == null || challenge.length() < 16 || challenge.length() > 128) return false;
        return B64.fromUrl(challenge) != null;
    }

    /** What the door key signs: `"orq-door-1\n" + mode + "\n" + rp + "\n" + challenge`. */
    public static byte[] doorMessage(String mode, String rp, String challenge) {
        if (!isDoorMode(mode) || !isRp(rp) || !isChallenge(challenge)) throw new IllegalArgumentException("door");
        return ("orq-door-1\n" + mode + "\n" + rp + "\n" + challenge).getBytes(StandardCharsets.UTF_8);
    }

    /** The identifier of a request, as the page chose it: short and printable, or it is not answered. */
    public static boolean isId(String id) {
        if (id == null || id.isEmpty() || id.length() > 64) return false;
        for (int i = 0; i < id.length(); i++) {
            char c = id.charAt(i);
            if (c < 0x21 || c > 0x7e) return false;
        }
        return true;
    }

    public static Map<String, Object> ok(String id) {
        Map<String, Object> detail = new LinkedHashMap<>();
        detail.put("id", id);
        detail.put("ok", Boolean.TRUE);
        return detail;
    }

    /** @param code a word for the client to tell cases apart; `error` is the sentence for the person */
    public static Map<String, Object> fail(String id, String code, String error) {
        Map<String, Object> detail = new LinkedHashMap<>();
        detail.put("id", id);
        detail.put("ok", Boolean.FALSE);
        detail.put("code", code);
        detail.put("error", error);
        return detail;
    }

    /**
     * The script that raises `orq-native` on `window` with this `detail`. The detail is written as
     * ASCII-only JSON, which is also a JavaScript literal: whatever the values say, they stay data.
     */
    public static String script(Map<String, Object> detail) {
        return "window.dispatchEvent(new CustomEvent('" + EVENT + "',{detail:" + Json.write(detail) + "}));";
    }
}
