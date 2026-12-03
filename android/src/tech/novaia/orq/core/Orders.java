package tech.novaia.orq.core;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.SecureRandom;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * An order signed and sealed natively (docs/protocolo-rc.md §5): what a notice's button sends with
 * `POST /order` (§7), without the web view. The same envelope and the same signature as the web
 * client's, so the computer cannot tell them apart and checks them the same way.
 *
 * Only `decision.answer` is ever built here: a notification answers a question or a permission, and
 * nothing else leaves the app without the person in front of it.
 */
public final class Orders {
    private Orders() {}

    private static final SecureRandom RANDOM = new SecureRandom();

    /** `K`: signs the orders. */
    public static byte[] signKey(byte[] secret) {
        return Seal.hmac(secret, "orq-rc-1 orders");
    }

    public static String aad(String sid, String dev, long n) {
        return "orq-rc-2 order\n" + sid + "\n" + dev + "\n" + n;
    }

    /** `hex(HMAC-SHA256(K, "orq-rc-2\n" + sid + "\n" + dev + "\n" + n + "\n" + body))`. */
    public static String sign(byte[] secret, String sid, String dev, long n, String body) {
        return B64.hex(Seal.hmac(signKey(secret), "orq-rc-2\n" + sid + "\n" + dev + "\n" + n + "\n" + body));
    }

    /** The clear JSON of an answer. */
    public static String answer(String decision, String text) {
        Map<String, Object> order = new LinkedHashMap<>();
        order.put("op", "decision.answer");
        order.put("id", decision);
        order.put("answer", text);
        return Json.write(order);
    }

    /** What `POST /order` takes: `{"sid","n","body","sig"}`. `nonce` null: twelve random bytes. */
    public static String frame(byte[] secret, String sid, String dev, long n, String clear, byte[] nonce) throws GeneralSecurityException {
        if (nonce == null) {
            nonce = new byte[12];
            RANDOM.nextBytes(nonce);
        }
        String body = Seal.seal(Seal.sealKey(secret), nonce, clear.getBytes(StandardCharsets.UTF_8), aad(sid, dev, n));
        Map<String, Object> frame = new LinkedHashMap<>();
        frame.put("sid", sid);
        frame.put("n", n);
        frame.put("body", body);
        frame.put("sig", sign(secret, sid, dev, n, body));
        return Json.write(frame);
    }

    /** What the computer said about order `n`. */
    public static final class Outcome {
        /** True: done. False: refused, and `error` says why. Null: sent, but its answer was not seen. */
        public final Boolean ok;
        public final String error;

        Outcome(Boolean ok, String error) {
            this.ok = ok;
            this.error = error;
        }
    }

    /**
     * Reads the answer of `POST /order` (`{"ok":true,"reply":"<the computer's envelope, framed>"|null}`).
     * The envelope is opened with the house key, and only a `result` for this same `n` counts: anything
     * else that came first means the order went, and nothing is known of how it ended.
     */
    public static Outcome outcome(String body, Notices.House house, long n) {
        Map<String, Object> answer = Json.object(body);
        String reply = answer == null ? null : Json.string(answer, "reply");
        Map<String, Object> framed = reply == null ? null : Json.object(reply);
        String sid = framed == null ? null : Json.string(framed, "sid");
        String k = framed == null ? null : Json.string(framed, "k");
        String c = framed == null ? null : Json.string(framed, "c");
        if (house == null || sid == null || k == null || c == null || !k.startsWith(house.kid + ".")) return new Outcome(null, null);
        Map<String, Object> clear;
        try {
            byte[] opened = Seal.open(Seal.bootKey(house.key, k.substring(house.kid.length() + 1)), c, Seal.msgAad(sid, k));
            clear = Json.object(new String(opened, StandardCharsets.UTF_8));
        } catch (GeneralSecurityException | RuntimeException e) {
            return new Outcome(null, null);
        }
        if (clear == null || !"result".equals(Json.string(clear, "t")) || Json.whole(clear, "n", -1) != n) return new Outcome(null, null);
        if (Boolean.TRUE.equals(clear.get("ok"))) return new Outcome(Boolean.TRUE, null);
        String error = Notices.tidy(Json.string(clear, "error"), 200);
        return new Outcome(Boolean.FALSE, error.isEmpty() ? "El ordenador no lo aceptó." : error);
    }
}
