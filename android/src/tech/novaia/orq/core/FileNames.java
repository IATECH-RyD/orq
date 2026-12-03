package tech.novaia.orq.core;

import java.util.Locale;

/**
 * Names and types of what the person saves from a ticket's deliveries. Both come from agents: the
 * name becomes one plain file name, and the type only ever decides whether «Abrir con» is offered.
 */
public final class FileNames {
    private FileNames() {}

    /** No file saved through the bridge is larger than this (docs: the client opens up to 256 MB). */
    public static final long MAX_BYTES = 300L * 1024 * 1024;

    private static final int MAX_LENGTH = 100;
    private static final String FALLBACK = "archivo";

    /** Windows' reserved device names: harmless on Android, a nuisance when the file is copied to a PC. */
    private static final String[] RESERVED = {
        "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
        "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
    };

    /** One safe file name out of whatever arrived: no folders, no controls, not hidden, not too long. */
    public static String clean(String name) {
        if (name == null) return FALLBACK;
        int cut = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        String last = name.substring(cut + 1);
        StringBuilder out = new StringBuilder();
        boolean space = false;
        for (int i = 0; i < last.length(); ) {
            int c = last.codePointAt(i);
            i += Character.charCount(c);
            if (Character.isWhitespace(c) || Character.isSpaceChar(c)) {
                space = out.length() > 0;
                continue;
            }
            boolean drop = c < 0x20 || c == 0x7f || (c >= 0x80 && c < 0xa0)
                || c == 0x200e || c == 0x200f || (c >= 0x202a && c <= 0x202e) || (c >= 0x2066 && c <= 0x2069) // direction marks
                || c == 0xfeff || c == 0xfffd || Character.getType(c) == Character.SURROGATE
                || Character.getType(c) == Character.UNASSIGNED || Character.getType(c) == Character.PRIVATE_USE;
            if (drop) continue;
            if (space) out.append(' ');
            space = false;
            if (c == '<' || c == '>' || c == ':' || c == '"' || c == '|' || c == '?' || c == '*') out.append('_');
            else out.appendCodePoint(c);
        }
        String text = strip(out.toString());
        if (text.isEmpty()) return FALLBACK;

        int dot = text.lastIndexOf('.');
        String stem = dot > 0 ? text.substring(0, dot) : text;
        String extension = dot > 0 ? text.substring(dot) : ""; // with its dot
        if (extension.length() > 12) { stem = text; extension = ""; }
        int room = MAX_LENGTH - extension.length();
        if (stem.length() > room) {
            int end = room;
            if (Character.isHighSurrogate(stem.charAt(end - 1))) end--;
            stem = strip(stem.substring(0, end));
        }
        if (stem.isEmpty()) stem = FALLBACK;
        for (String reserved : RESERVED) {
            if (stem.equalsIgnoreCase(reserved)) { stem = "_" + stem; break; }
        }
        return stem + extension;
    }

    /** Without the dots and spaces at either end: a name that starts with a dot is a hidden file. */
    private static String strip(String text) {
        int start = 0;
        int end = text.length();
        while (start < end && (text.charAt(start) == '.' || text.charAt(start) == ' ')) start++;
        while (end > start && (text.charAt(end - 1) == '.' || text.charAt(end - 1) == ' ')) end--;
        return text.substring(start, end);
    }

    /** The types the computer declares that a viewer can show (§6). Everything else is only saved. */
    private static final String[] VIEWABLE = {
        "text/plain", "image/png", "image/jpeg", "image/gif", "image/webp", "video/mp4", "video/webm",
        "audio/mpeg", "audio/wav", "audio/ogg", "application/pdf",
    };

    /** Extensions that are programs for someone: saved like any file, never offered to be opened. */
    private static final String[] NEVER_OPEN = {
        "apk", "apks", "apkm", "xapk", "aab", "apex", "jar", "dex", "so", "sh", "bat", "cmd", "exe", "msi",
        "ps1", "vbs", "js", "jse", "hta", "scr", "lnk", "url", "desktop", "html", "htm", "xhtml", "svg",
    };

    /**
     * The type to offer «Abrir con» with, or null when the file is only saved. Decided by what the
     * client declared, never by what Android would guess from the name: an `.apk` is not opened.
     */
    public static String viewable(String name, String mime) {
        if (mime == null) return null;
        int semicolon = mime.indexOf(';');
        String type = (semicolon < 0 ? mime : mime.substring(0, semicolon)).trim().toLowerCase(Locale.ROOT);
        boolean known = false;
        for (String viewable : VIEWABLE) if (viewable.equals(type)) known = true;
        if (!known) return null;
        String clean = clean(name);
        int dot = clean.lastIndexOf('.');
        String extension = dot < 0 ? "" : clean.substring(dot + 1).toLowerCase(Locale.ROOT);
        for (String never : NEVER_OPEN) if (never.equals(extension)) return null;
        return type;
    }

    /** `name (2).ext`: the n-th candidate when a name is taken. */
    public static String numbered(String name, int n) {
        if (n <= 1) return name;
        int dot = name.lastIndexOf('.');
        if (dot <= 0) return name + " (" + n + ")";
        return name.substring(0, dot) + " (" + n + ")" + name.substring(dot);
    }
}
