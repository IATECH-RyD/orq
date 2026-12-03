package tech.novaia.orq.core;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * JSON, small and strict, without Android: the same code runs in the app and in the plain-JVM tests.
 * Objects are `Map<String, Object>`, arrays `List<Object>`, numbers `Long` (when whole) or `Double`.
 *
 * `write` produces ASCII only: every other character goes as `\\uXXXX`, so the text can be handed to
 * `evaluateJavascript` inside a script without anything in it being able to end the literal.
 */
public final class Json {
    public static final class Bad extends RuntimeException {
        private static final long serialVersionUID = 1L;

        Bad(String what) { super(what); }
    }

    private static final int MAX_DEPTH = 32;

    private final String s;
    private int i;

    private Json(String text) { s = text; }

    public static Object parse(String text) {
        if (text == null) throw new Bad("null");
        Json p = new Json(text);
        p.space();
        Object value = p.value(0);
        p.space();
        if (p.i != p.s.length()) throw new Bad("text after the value");
        return value;
    }

    /** The object in `text`, or null if `text` is not JSON or is not an object. */
    public static Map<String, Object> object(String text) {
        try {
            return asObject(parse(text));
        } catch (Bad e) {
            return null;
        }
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asObject(Object value) {
        return value instanceof Map ? (Map<String, Object>) value : null;
    }

    @SuppressWarnings("unchecked")
    public static List<Object> asList(Object value) {
        return value instanceof List ? (List<Object>) value : null;
    }

    /** The string at `key`, or null if it is missing or is something else. */
    public static String string(Map<String, Object> object, String key) {
        Object value = object == null ? null : object.get(key);
        return value instanceof String ? (String) value : null;
    }

    public static long whole(Map<String, Object> object, String key, long otherwise) {
        Object value = object == null ? null : object.get(key);
        if (value instanceof Long) return (Long) value;
        if (value instanceof Double) {
            double d = (Double) value;
            if (d >= -9.0e18 && d <= 9.0e18) return (long) d;
        }
        return otherwise;
    }

    // ---- reading ------------------------------------------------------------------------------

    private void space() {
        while (i < s.length()) {
            char c = s.charAt(i);
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') i++;
            else break;
        }
    }

    private Object value(int depth) {
        if (depth > MAX_DEPTH) throw new Bad("too deep");
        if (i >= s.length()) throw new Bad("cut short");
        char c = s.charAt(i);
        if (c == '{') return object(depth);
        if (c == '[') return array(depth);
        if (c == '"') return string();
        if (c == 't') return word("true", Boolean.TRUE);
        if (c == 'f') return word("false", Boolean.FALSE);
        if (c == 'n') return word("null", null);
        return number();
    }

    private Object word(String word, Object value) {
        if (!s.startsWith(word, i)) throw new Bad("unknown word");
        i += word.length();
        return value;
    }

    private Map<String, Object> object(int depth) {
        Map<String, Object> out = new LinkedHashMap<>();
        i++;
        space();
        if (peek() == '}') { i++; return out; }
        while (true) {
            space();
            if (peek() != '"') throw new Bad("a key is a string");
            String key = string();
            space();
            if (peek() != ':') throw new Bad("':' expected");
            i++;
            space();
            out.put(key, value(depth + 1));
            space();
            char c = peek();
            i++;
            if (c == '}') return out;
            if (c != ',') throw new Bad("',' or '}' expected");
        }
    }

    private List<Object> array(int depth) {
        List<Object> out = new ArrayList<>();
        i++;
        space();
        if (peek() == ']') { i++; return out; }
        while (true) {
            space();
            out.add(value(depth + 1));
            space();
            char c = peek();
            i++;
            if (c == ']') return out;
            if (c != ',') throw new Bad("',' or ']' expected");
        }
    }

    private char peek() {
        if (i >= s.length()) throw new Bad("cut short");
        return s.charAt(i);
    }

    private String string() {
        StringBuilder out = new StringBuilder();
        i++;
        while (true) {
            char c = peek();
            i++;
            if (c == '"') return out.toString();
            if (c < 0x20) throw new Bad("control character in a string");
            if (c != '\\') { out.append(c); continue; }
            char e = peek();
            i++;
            switch (e) {
                case '"': out.append('"'); break;
                case '\\': out.append('\\'); break;
                case '/': out.append('/'); break;
                case 'b': out.append('\b'); break;
                case 'f': out.append('\f'); break;
                case 'n': out.append('\n'); break;
                case 'r': out.append('\r'); break;
                case 't': out.append('\t'); break;
                case 'u':
                    if (i + 4 > s.length()) throw new Bad("cut short");
                    int code = 0;
                    for (int k = 0; k < 4; k++) {
                        int digit = Character.digit(s.charAt(i + k), 16);
                        if (digit < 0) throw new Bad("bad \\u");
                        code = code * 16 + digit;
                    }
                    i += 4;
                    out.append((char) code);
                    break;
                default: throw new Bad("bad escape");
            }
        }
    }

    private Object number() {
        int start = i;
        if (peek() == '-') i++;
        int digits = i;
        while (i < s.length() && Character.digit(s.charAt(i), 10) >= 0 && s.charAt(i) < 128) i++;
        if (i == digits) throw new Bad("not a value");
        if (s.charAt(digits) == '0' && i - digits > 1) throw new Bad("leading zero");
        boolean whole = true;
        if (i < s.length() && s.charAt(i) == '.') {
            whole = false;
            i++;
            int from = i;
            while (i < s.length() && s.charAt(i) >= '0' && s.charAt(i) <= '9') i++;
            if (i == from) throw new Bad("digits after '.'");
        }
        if (i < s.length() && (s.charAt(i) == 'e' || s.charAt(i) == 'E')) {
            whole = false;
            i++;
            if (i < s.length() && (s.charAt(i) == '+' || s.charAt(i) == '-')) i++;
            int from = i;
            while (i < s.length() && s.charAt(i) >= '0' && s.charAt(i) <= '9') i++;
            if (i == from) throw new Bad("digits after 'e'");
        }
        String text = s.substring(start, i);
        try {
            if (whole && text.length() <= 18) return Long.parseLong(text);
            return Double.parseDouble(text);
        } catch (NumberFormatException e) {
            throw new Bad("not a number");
        }
    }

    // ---- writing ------------------------------------------------------------------------------

    public static String write(Object value) {
        StringBuilder out = new StringBuilder();
        put(out, value);
        return out.toString();
    }

    private static void put(StringBuilder out, Object value) {
        if (value == null) {
            out.append("null");
        } else if (value instanceof String) {
            quote(out, (String) value);
        } else if (value instanceof Boolean) {
            out.append(((Boolean) value) ? "true" : "false");
        } else if (value instanceof Integer || value instanceof Long) {
            out.append(((Number) value).longValue());
        } else if (value instanceof Number) {
            double d = ((Number) value).doubleValue();
            if (Double.isNaN(d) || Double.isInfinite(d)) out.append("null");
            else out.append(d);
        } else if (value instanceof Map) {
            out.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) out.append(',');
                first = false;
                quote(out, String.valueOf(entry.getKey()));
                out.append(':');
                put(out, entry.getValue());
            }
            out.append('}');
        } else if (value instanceof Iterable) {
            out.append('[');
            boolean first = true;
            for (Object item : (Iterable<?>) value) {
                if (!first) out.append(',');
                first = false;
                put(out, item);
            }
            out.append(']');
        } else {
            quote(out, value.toString());
        }
    }

    private static void quote(StringBuilder out, String text) {
        out.append('"');
        for (int k = 0; k < text.length(); k++) {
            char c = text.charAt(k);
            if (c == '"') out.append("\\\"");
            else if (c == '\\') out.append("\\\\");
            else if (c >= 0x20 && c < 0x7f && c != '<' && c != '>' && c != '&' && c != '\'') out.append(c);
            else {
                out.append("\\u");
                String hex = Integer.toHexString(c);
                for (int pad = hex.length(); pad < 4; pad++) out.append('0');
                out.append(hex);
            }
        }
        out.append('"');
    }
}
