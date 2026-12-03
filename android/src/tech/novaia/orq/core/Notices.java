package tech.novaia.orq.core;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * What the notice service does with the relay's answers (docs/protocolo-rc.md §2, §4, §7), apart from
 * the network and the notifications: who it says it is, how it opens the house key and each notice.
 */
public final class Notices {
    private Notices() {}

    public static final String GENERIC = "orq: algo te espera";

    /** What identifies the phone in `GET /key` and `GET /notices`: `<D>.<A>`. */
    public static String bearer(String dev, byte[] secret) {
        return dev + "." + Seal.auth(secret);
    }

    /** The house key as a phone holds it. */
    public static final class House {
        public final String pc;
        public final String kid;
        final byte[] key;

        House(String pc, String kid, byte[] key) {
            this.pc = pc;
            this.kid = kid;
            this.key = key;
        }
    }

    /**
     * Opens the answer of `GET /key` (`{"ok":true,"pc":"…","kid":"…","wrap":"<sobre>"}`) with the
     * phone's `E`. Null if it is not that or it does not open: then there is no house key.
     */
    public static House openHouse(String body, String dev, byte[] secret) {
        Map<String, Object> answer = Json.object(body);
        String pc = Json.string(answer, "pc");
        String kid = Json.string(answer, "kid");
        String wrap = Json.string(answer, "wrap");
        if (!B64.isHex(pc, 12) || !B64.isHex(kid, 8) || wrap == null) return null;
        try {
            byte[] key = Seal.open(Seal.sealKey(secret), wrap, Seal.wrapAad(pc, dev, kid));
            return key.length == 32 ? new House(pc, kid, key) : null;
        } catch (GeneralSecurityException e) {
            return null;
        }
    }

    /** A notice as the relay hands it over: closed. */
    public static final class Envelope {
        /** Opaque (32 hexadecimals): only good for not showing the same notice twice. */
        public final String id;
        public final String sid;
        public final long at;
        public final String k;
        final String c;

        Envelope(String id, String sid, long at, String k, String c) {
            this.id = id;
            this.sid = sid;
            this.at = at;
            this.k = k;
            this.c = c;
        }

        /** The `kid` of the house key that closed it; null if `k` is not `<kid>.<boot>`. */
        public String kid() {
            return splitK(k) == null ? null : splitK(k)[0];
        }
    }

    private static String[] splitK(String k) {
        if (k == null) return null;
        int dot = k.indexOf('.');
        if (dot < 0) return null;
        String kid = k.substring(0, dot);
        String boot = k.substring(dot + 1);
        return B64.isHex(kid, 8) && B64.isHex(boot, 16) ? new String[] {kid, boot} : null;
    }

    /**
     * The envelopes in the answer of `GET /notices` (`{"notices":[{"id","sid","at","k","c"}]}`).
     * Null if the answer is not that at all; an item that is not an envelope is skipped.
     */
    public static List<Envelope> list(String body) {
        Map<String, Object> answer = Json.object(body);
        List<Object> items = answer == null ? null : Json.asList(answer.get("notices"));
        if (items == null) return null;
        List<Envelope> out = new ArrayList<>();
        for (Object item : items) {
            Map<String, Object> one = Json.asObject(item);
            String id = Json.string(one, "id");
            if (id == null || id.isEmpty() || id.length() > 128) continue;
            out.add(new Envelope(id, Json.string(one, "sid"), Json.whole(one, "at", 0), Json.string(one, "k"), Json.string(one, "c")));
        }
        return out;
    }

    /** What the person is shown. */
    public static final class Notice {
        /** False when the envelope could not be opened: the texts are the generic ones. */
        public final boolean opened;
        public final String title;
        public final String text;
        /** `ticket=<sid>/<id>` to open the app at, or null for its first screen. */
        public final String fragment;
        /** What this notice replaces: `<sid>/<group>` (a ticket has one notice, which changes), or null. */
        public final String group;
        /** True when someone is stopped or something broke: it sounds. The rest arrives quietly. */
        public final boolean urgent;
        /** The session it came from, for an answer to go back to. */
        public final String sid;
        /** A decision that may be answered from the notice (`D-012`), or null. */
        public final String decision;
        /** Its answers, as buttons (a permission) or suggestions (a question). Never null. */
        public final List<String> answers;
        /** Whether a text of one's own is welcome (a question of the Maestro's). */
        public final boolean free;

        Notice(boolean opened, String title, String text, String fragment) {
            this(opened, title, text, fragment, null, true, null, null, new ArrayList<>(), false);
        }

        Notice(boolean opened, String title, String text, String fragment, String group, boolean urgent,
               String sid, String decision, List<String> answers, boolean free) {
            this.opened = opened;
            this.title = title;
            this.text = text;
            this.fragment = fragment;
            this.group = group;
            this.urgent = urgent;
            this.sid = sid;
            this.decision = decision;
            this.answers = answers;
            this.free = free;
        }
    }

    /** A decision's id as the computer writes them: `D-` and digits. */
    static boolean isDecision(String id) {
        return id != null && id.matches("D-[0-9]{1,6}");
    }

    /**
     * Opens one. The clear text is
     * `{"t":"notice","id":"…","event":"…","title":"…","text":"…","ticket":"T-012","group":"T-012","level":"urgente"}`; an `event` the app
     * does not know is shown all the same. Whatever does not open, or is not a notice, becomes the
     * generic one: the person still learns that something waits.
     */
    public static Notice open(Envelope envelope, House house) {
        Notice generic = new Notice(false, "orq", GENERIC, null);
        String[] k = splitK(envelope.k);
        if (house == null || k == null || !k[0].equals(house.kid) || envelope.c == null || !Link.isSid(envelope.sid)) return generic;
        Map<String, Object> clear;
        try {
            byte[] opened = Seal.open(Seal.bootKey(house.key, k[1]), envelope.c, Seal.msgAad(envelope.sid, envelope.k));
            clear = Json.object(new String(opened, StandardCharsets.UTF_8));
        } catch (GeneralSecurityException e) {
            return generic;
        }
        if (clear == null || !"notice".equals(Json.string(clear, "t"))) return generic;
        String title = tidy(Json.string(clear, "title"), 120);
        String text = tidy(Json.string(clear, "text"), 600);
        if (title.isEmpty() && text.isEmpty()) return generic;
        if (title.isEmpty()) title = "orq";
        String ticket = Json.string(clear, "ticket");
        String fragment = Link.isName(ticket) ? "ticket=" + envelope.sid + "/" + ticket : null;
        // `group` and `level` came with the notices written for people (2026-11-29); an older computer
        // sends neither: then every notice stands alone and sounds, as before
        String group = Json.string(clear, "group");
        String level = Json.string(clear, "level");
        // what may be answered from the notice itself (2026-11-30): a decision, and its answers
        String decision = Json.string(clear, "decision");
        List<String> answers = new ArrayList<>();
        if (!isDecision(decision)) decision = null;
        List<Object> offered = decision == null ? null : Json.asList(clear.get("answers"));
        if (offered != null) {
            for (Object one : offered) {
                String answer = one instanceof String ? tidy((String) one, 60) : "";
                if (!answer.isEmpty() && answers.size() < 5 && !answers.contains(answer)) answers.add(answer);
            }
        }
        boolean free = decision != null && Boolean.TRUE.equals(clear.get("free"));
        if (decision != null && answers.isEmpty() && !free) decision = null;
        return new Notice(true, title, text, fragment, Link.isName(group) ? envelope.sid + "/" + group : null,
            level == null || !"normal".equals(level), envelope.sid, decision, answers, free);
    }

    /** One line of plain text out of what an agent wrote: no controls, no runs of spaces, not endless. */
    static String tidy(String text, int max) {
        if (text == null) return "";
        StringBuilder out = new StringBuilder();
        boolean space = false;
        for (int i = 0; i < text.length() && out.length() < max; ) {
            int c = text.codePointAt(i);
            i += Character.charCount(c);
            if (Character.isWhitespace(c) || Character.isSpaceChar(c) || Character.isISOControl(c)) {
                space = out.length() > 0;
                continue;
            }
            int type = Character.getType(c);
            if (type == Character.FORMAT || type == Character.SURROGATE || type == Character.UNASSIGNED || type == Character.PRIVATE_USE) continue;
            if (space) out.append(' ');
            space = false;
            out.appendCodePoint(c);
        }
        if (out.length() >= max) out.append('…');
        return out.toString();
    }
}
