package tech.novaia.orq.core;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The tests of everything in the app that does not need Android, run with the JDK alone
 * (`android/test.ps1`). No framework: each `check` is a line of the report, and one that fails makes
 * the run fail.
 *
 * Arguments: the repository's root, to read `docs/protocolo-rc-vectores.json` (the known answers the
 * computer's real implementation wrote) and, if it is there, the relay's `STATIC_CSP`.
 */
public final class CoreTest {
    private static int passed;
    private static int failed;

    private static void check(String what, boolean ok) {
        if (ok) {
            passed++;
        } else {
            failed++;
            System.out.println("  FALLA  " + what);
        }
    }

    private static void same(String what, Object expected, Object got) {
        boolean ok = expected == null ? got == null : expected.equals(got);
        if (!ok) System.out.println("         esperado: " + expected + "\n         obtenido: " + got);
        check(what, ok);
    }

    private static byte[] unhex(String hex) {
        byte[] out = new byte[hex.length() / 2];
        for (int i = 0; i < out.length; i++) out[i] = (byte) Integer.parseInt(hex.substring(2 * i, 2 * i + 2), 16);
        return out;
    }

    private static Map<String, Object> at(Map<String, Object> object, String key) {
        return Json.asObject(object.get(key));
    }

    public static void main(String[] args) throws Exception {
        Path root = Paths.get(args.length > 0 ? args[0] : "..");
        section("base64url y hexadecimal");
        base64();
        section("JSON");
        json();
        section("secretos y sobres contra docs/protocolo-rc-vectores.json");
        vectors(root.resolve("docs").resolve("protocolo-rc-vectores.json"));
        section("avisos");
        notices(root.resolve("docs").resolve("protocolo-rc-vectores.json"));
        section("respuestas desde un aviso");
        answers(root.resolve("docs").resolve("protocolo-rc-vectores.json"));
        section("archivos del cliente dentro del APK");
        assets();
        csp(root.resolve("relay").resolve("src").resolve("http.ts"));
        section("enlaces de emparejamiento");
        links();
        section("el puente");
        bridge(root.resolve("docs").resolve("protocolo-rc-vectores.json"));
        section("nombres de archivo");
        names();
        section("esperas");
        backoff();
        section("pantalla completa del reproductor");
        fullScreen();
        System.out.println();
        System.out.println(passed + " comprobaciones correctas, " + failed + " fallidas");
        if (failed > 0) System.exit(1);
    }

    private static void section(String name) {
        System.out.println("- " + name);
    }

    // ---------------------------------------------------------------------------------------------

    private static void base64() {
        byte[] all = new byte[256];
        for (int i = 0; i < 256; i++) all[i] = (byte) i;
        String text = B64.url(all);
        check("sin relleno ni + ni /", text.indexOf('=') < 0 && text.indexOf('+') < 0 && text.indexOf('/') < 0);
        check("ida y vuelta", Arrays.equals(all, B64.fromUrl(text)));
        same("32 bytes son 43 caracteres", 43, B64.url(new byte[32]).length());
        check("con relleno no es base64url del protocolo", B64.fromUrl("AAAA====") == null && B64.fromUrl("AA==") == null);
        check("con + o / no lo es", B64.fromUrl("ab+/") == null);
        check("un largo imposible no lo es", B64.fromUrl("A") == null && B64.fromUrl("AAAAA") == null);
        check("vacío son cero bytes", B64.fromUrl("").length == 0);
        check("null no lo es", B64.fromUrl(null) == null);
        check("any: alfabeto normal con relleno", Arrays.equals(new byte[] {(byte) 0xfb, (byte) 0xff}, B64.any("+/8=")));
        check("any: alfabeto de URL sin relleno", Arrays.equals(new byte[] {(byte) 0xfb, (byte) 0xff}, B64.any("-_8")));
        check("any: con saltos de línea", Arrays.equals("hola".getBytes(StandardCharsets.UTF_8), B64.any("aG9s\r\nYQ==")));
        check("any: basura", B64.any("a b$c") == null && B64.any("A") == null);
        same("hex", "00ff10", B64.hex(new byte[] {0, (byte) 0xff, 16}));
        check("isHex", B64.isHex("a1b2c3d4e5f6", 12) && !B64.isHex("A1B2C3D4E5F6", 12) && !B64.isHex("a1b2c3d4e5f", 12) && !B64.isHex(null, 12));
    }

    private static void json() {
        Map<String, Object> o = Json.object("{\"a\":1,\"b\":[true,false,null,-2.5e1,\"x\\n\\u00f1\\ud83d\\ude00\"],\"c\":{\"d\":\"\"}} ");
        check("objeto", o != null);
        same("entero", 1L, o.get("a"));
        List<Object> b = Json.asList(o.get("b"));
        same("lista", 5, b.size());
        same("decimal", -25.0, b.get(3));
        same("escapes y pares suplentes", "x\n\u00f1\ud83d\ude00", b.get(4));
        same("anidado", "", Json.string(at(o, "c"), "d"));
        same("whole con decimal", 1764300000L, Json.whole(Json.object("{\"at\":1764300000.0}"), "at", -1));
        same("whole sin clave", -1L, Json.whole(o, "zz", -1));
        check("string de algo que no es texto", Json.string(o, "a") == null);
        for (String bad : new String[] {"", "{", "{\"a\":}", "[1,]", "{\"a\":1,}", "01", "1 2", "\"a\nb\"", "{'a':1}", "nul", "\"\\x\"", "[1 2]", "-", "1.", "\"abc"}) {
            check("rechaza " + bad.replace("\n", "\\n"), Json.object(bad) == null && !parses(bad));
        }
        StringBuilder deep = new StringBuilder();
        for (int i = 0; i < 100; i++) deep.append('[');
        check("rechaza cien niveles", !parses(deep.toString()));

        Map<String, Object> detail = new LinkedHashMap<>();
        detail.put("id", "a\"b\\c");
        detail.put("ok", true);
        detail.put("n", 7L);
        detail.put("error", "¿Qué? </script>\u2028'\n\u0000");
        detail.put("nada", null);
        String written = Json.write(detail);
        same("escribe solo ASCII y sin < > & '",
            "{\"id\":\"a\\\"b\\\\c\",\"ok\":true,\"n\":7,\"error\":\"\\u00bfQu\\u00e9? \\u003c/script\\u003e\\u2028\\u0027\\u000a\\u0000\",\"nada\":null}",
            written);
        same("lo que escribe se vuelve a leer igual", detail, Json.parse(written));
    }

    private static boolean parses(String text) {
        try {
            Json.parse(text);
            return true;
        } catch (Json.Bad e) {
            return false;
        }
    }

    // ---------------------------------------------------------------------------------------------

    private static Map<String, Object> load(Path file) throws Exception {
        return Json.asObject(Json.parse(new String(Files.readAllBytes(file), StandardCharsets.UTF_8)));
    }

    private static void vectors(Path file) throws Exception {
        Map<String, Object> v = load(file);
        Map<String, Object> pairing = at(v, "pairing");
        byte[] secret = B64.fromUrl(Json.string(pairing, "secret"));
        same("S son 32 bytes", 32, secret.length);
        String dev = Json.string(pairing, "dev");
        String pc = Json.string(pairing, "pc");
        String sid = Json.string(pairing, "sid");

        same("A = HMAC-SHA256(S, \"orq-rc-1 relay\") en base64url", Json.string(pairing, "A"), Seal.auth(secret));
        same("E = HMAC-SHA256(S, \"orq-rc-2 seal\")", Json.string(pairing, "E_hex"), B64.hex(Seal.sealKey(secret)));
        same("K = HMAC-SHA256(S, \"orq-rc-1 orders\")", Json.string(pairing, "K_hex"), B64.hex(Seal.hmac(secret, "orq-rc-1 orders")));
        same("SHA-256(A) sobre sus 43 caracteres", Json.string(pairing, "A_sha256"),
            B64.hex(java.security.MessageDigest.getInstance("SHA-256").digest(Seal.auth(secret).getBytes(StandardCharsets.US_ASCII))));
        same("credencial <D>.<A>", dev + "." + Json.string(pairing, "A"), Notices.bearer(dev, secret));

        Map<String, Object> house = at(v, "house");
        String kid = Json.string(house, "kid");
        byte[] mk = unhex(Json.string(house, "MK_hex"));
        Map<String, Object> wrap = at(house, "wrap");
        same("aad de wrap", Json.string(wrap, "aad"), Seal.wrapAad(pc, dev, kid));
        String sealed = Json.string(wrap, "sealed");
        check("wrap abre con E y da MK", Arrays.equals(mk, Seal.open(Seal.sealKey(secret), sealed, Seal.wrapAad(pc, dev, kid))));
        same("wrap se cierra igual con su nonce", sealed,
            Seal.seal(Seal.sealKey(secret), unhex(Json.string(wrap, "nonce_hex")), mk, Seal.wrapAad(pc, dev, kid)));
        check("wrap no abre con otro dispositivo en el aad", !opens(Seal.sealKey(secret), sealed, Seal.wrapAad(pc, "a1b2c3d4e5f7", kid)));
        check("wrap no abre con otro kid", !opens(Seal.sealKey(secret), sealed, Seal.wrapAad(pc, dev, "5e1d0c78")));
        check("wrap no abre con otra clave", !opens(mk, sealed, Seal.wrapAad(pc, dev, kid)));
        check("wrap con un bit cambiado no abre", !opens(Seal.sealKey(secret), flip(sealed), Seal.wrapAad(pc, dev, kid)));
        check("un sobre cortado no es un sobre", !opens(Seal.sealKey(secret), sealed.substring(0, 20), Seal.wrapAad(pc, dev, kid)));
        check("un sobre con relleno no es un sobre", !opens(Seal.sealKey(secret), sealed + "=", Seal.wrapAad(pc, dev, kid)));

        Map<String, Object> boot = at(v, "boot");
        String k = Json.string(boot, "k");
        byte[] ck = Seal.bootKey(mk, Json.string(boot, "id"));
        same("CK = HMAC-SHA256(MK, \"orq-rc-2 boot\\n\" + boot)", Json.string(boot, "CK_hex"), B64.hex(ck));
        same("aad de mensaje", Json.string(boot, "aad"), Seal.msgAad(sid, k));
        for (Object item : Json.asList(boot.get("envelopes"))) {
            Map<String, Object> one = Json.asObject(item);
            long counter = Json.whole(one, "counter", -1);
            String c = Json.string(at(one, "envelope"), "c");
            same("contador del sobre " + counter + " en su nonce", counter, Seal.counter(c));
            byte[] clear = Seal.open(ck, c, Seal.msgAad(sid, k));
            same("el sobre " + counter + " abre y dice lo mismo", one.get("clear"), Json.parse(new String(clear, StandardCharsets.UTF_8)));
            byte[] nonce = new byte[12];
            nonce[11] = (byte) counter;
            same("el sobre " + counter + " se cierra igual", c, Seal.seal(ck, nonce, clear, Seal.msgAad(sid, k)));
            check("el sobre " + counter + " no abre para otra sesión", !opens(ck, c, Seal.msgAad(sid + "x", k)));
        }

        Map<String, Object> order = at(v, "order");
        check("una orden abre con E (misma función de sobres)",
            Json.string(order, "clear").equals(new String(Seal.open(Seal.sealKey(secret), Json.string(order, "body"), Json.string(order, "aad")), StandardCharsets.UTF_8)));
        Map<String, Object> card = at(v, "card");
        same("clave de tarjeta = HMAC-SHA256(MK, \"orq-rc-2 card\")", Json.string(card, "key_hex"), B64.hex(Seal.hmac(mk, "orq-rc-2 card")));
        same("counter de un sobre con nonce al azar", -1L, Seal.counter(Json.string(order, "body")));
    }

    private static boolean opens(byte[] key, String envelope, String aad) {
        try {
            Seal.open(key, envelope, aad);
            return true;
        } catch (java.security.GeneralSecurityException e) {
            return false;
        }
    }

    private static String flip(String envelope) {
        byte[] raw = B64.fromUrl(envelope);
        raw[raw.length / 2] ^= 1;
        return B64.url(raw);
    }

    private static void notices(Path file) throws Exception {
        Map<String, Object> v = load(file);
        Map<String, Object> pairing = at(v, "pairing");
        byte[] secret = B64.fromUrl(Json.string(pairing, "secret"));
        String dev = Json.string(pairing, "dev");
        String sid = Json.string(pairing, "sid");
        Map<String, Object> house = at(v, "house");

        Map<String, Object> keyAnswer = new LinkedHashMap<>();
        keyAnswer.put("ok", true);
        keyAnswer.put("pc", Json.string(pairing, "pc"));
        keyAnswer.put("kid", Json.string(house, "kid"));
        keyAnswer.put("wrap", Json.string(at(house, "wrap"), "sealed"));
        Notices.House opened = Notices.openHouse(Json.write(keyAnswer), dev, secret);
        check("GET /key abre la clave de la casa", opened != null && opened.kid.equals(Json.string(house, "kid")));
        check("GET /key de otro dispositivo no abre", Notices.openHouse(Json.write(keyAnswer), "ffffffffffff", secret) == null);
        check("GET /key con otro secreto no abre", Notices.openHouse(Json.write(keyAnswer), dev, new byte[32]) == null);
        check("GET /key que no es JSON", Notices.openHouse("<html>", dev, secret) == null);
        check("GET /key sin wrap", Notices.openHouse("{\"ok\":true,\"pc\":\"9f2c41aa07b3\",\"kid\":\"5e1d0c77\"}", dev, secret) == null);

        // exactly what GET /notices hands over: the second envelope of the vectors
        Map<String, Object> envelope = at(Json.asObject(Json.asList(at(v, "boot").get("envelopes")).get(1)), "envelope");
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", Json.string(envelope, "id"));
        item.put("sid", sid);
        item.put("at", 1764300000L);
        item.put("k", Json.string(envelope, "k"));
        item.put("c", Json.string(envelope, "c"));
        Map<String, Object> answer = new LinkedHashMap<>();
        answer.put("notices", Arrays.asList(item, "basura", new LinkedHashMap<String, Object>()));
        List<Notices.Envelope> list = Notices.list(Json.write(answer));
        same("GET /notices: un sobre, lo demás se salta", 1, list.size());
        Notices.Envelope one = list.get(0);
        same("el id de fuera es opaco y sirve para no repetir", "8b4f07dba62fb4ada5fc6d7333ef8195", one.id);
        same("kid del sobre", "5e1d0c77", one.kid());
        Notices.Notice notice = Notices.open(one, opened);
        check("el aviso abre", notice.opened);
        same("título", "T-012 te espera", notice.title);
        same("texto", "aprobado por el revisor", notice.text);
        same("a dónde lleva", "ticket=9f2c41aa07b3-5e1d0c77/T-012", notice.fragment);
        same("y ese fragmento es uno que la app acepta", notice.fragment, Link.ticket(notice.fragment));

        Notices.Notice blind = Notices.open(one, null);
        check("sin clave de la casa: aviso genérico", !blind.opened && blind.text.equals("orq: algo te espera") && blind.fragment == null);
        item.put("sid", "otra-sesion-0001");
        Notices.Notice moved = Notices.open(Notices.list(Json.write(answer)).get(0), opened);
        check("con otro sid no abre: genérico", !moved.opened);
        item.put("sid", sid);
        item.put("k", "ffffffff.0f1e2d3c4b5a6978");
        check("con otro kid: genérico (y la app vuelve a pedir la clave)", !Notices.open(Notices.list(Json.write(answer)).get(0), opened).opened);
        item.put("k", "sin punto");
        check("k mal formada: genérico", !Notices.open(Notices.list(Json.write(answer)).get(0), opened).opened
            && Notices.list(Json.write(answer)).get(0).kid() == null);
        // the first envelope is a snapshot: it opens, but it is not a notice
        Map<String, Object> snapshot = at(Json.asObject(Json.asList(at(v, "boot").get("envelopes")).get(0)), "envelope");
        item.put("k", Json.string(snapshot, "k"));
        item.put("c", Json.string(snapshot, "c"));
        check("un sobre que abre pero no es un aviso: genérico", !Notices.open(Notices.list(Json.write(answer)).get(0), opened).opened);

        check("una respuesta que no es la lista", Notices.list("{\"ok\":true}") == null && Notices.list("[]") == null && Notices.list("") == null);
        same("lista vacía", 0, Notices.list("{\"notices\":[]}").size());
        same("tidy quita controles y junta espacios", "a b c", Notices.tidy("  a\n\tb\u0000 \u200b c ", 50));
        same("tidy corta", "aaaa…", Notices.tidy("aaaaaaaa", 4));
    }

    /** 2026-11-30: a notice's buttons sign and seal a `decision.answer` here, as the web client would. */
    private static void answers(Path file) throws Exception {
        Map<String, Object> v = load(file);
        Map<String, Object> pairing = at(v, "pairing");
        byte[] secret = B64.fromUrl(Json.string(pairing, "secret"));
        String dev = Json.string(pairing, "dev");
        String sid = Json.string(pairing, "sid");
        Map<String, Object> order = at(v, "order");
        long n = Json.whole(order, "n", 0);
        same("aad de una orden", Json.string(order, "aad"), Orders.aad(sid, dev, n));
        same("firma de una orden = la del vector", Json.string(order, "sig"), Orders.sign(secret, sid, dev, n, Json.string(order, "body")));
        Map<String, Object> frame = Json.object(Orders.frame(secret, sid, dev, n, Json.string(order, "clear"), unhex(Json.string(order, "nonce_hex"))));
        same("con el nonce del vector, el mismo sobre", Json.string(order, "body"), Json.string(frame, "body"));
        same("y la misma firma", Json.string(order, "sig"), Json.string(frame, "sig"));
        same("y su sid y su n", sid + " " + n, Json.string(frame, "sid") + " " + Json.whole(frame, "n", 0));
        Map<String, Object> random = Json.object(Orders.frame(secret, sid, dev, n, "{}", null));
        check("sin nonce, uno al azar", !Json.string(random, "body").equals(Json.string(frame, "body")));
        same("una respuesta es decision.answer y nada más", "{\"op\":\"decision.answer\",\"id\":\"D-7\",\"answer\":\"Permitir \\\"ya\\\"\"}",
            Orders.answer("D-7", "Permitir \"ya\""));

        // what comes back: the computer's `result`, sealed with CK, framed by the relay
        Map<String, Object> house = at(v, "house");
        Map<String, Object> keyAnswer = new LinkedHashMap<>();
        keyAnswer.put("ok", true);
        keyAnswer.put("pc", Json.string(pairing, "pc"));
        keyAnswer.put("kid", Json.string(house, "kid"));
        keyAnswer.put("wrap", Json.string(at(house, "wrap"), "sealed"));
        Notices.House opened = Notices.openHouse(Json.write(keyAnswer), dev, secret);
        Map<String, Object> boot = at(v, "boot");
        String k = Json.string(boot, "k");
        byte[] ck = Seal.bootKey(unhex(Json.string(house, "MK_hex")), Json.string(boot, "id"));
        byte[] nonce = new byte[12];
        nonce[11] = 9;
        java.util.function.Function<String, String> reply = (clear) -> {
            try {
                Map<String, Object> framed = new LinkedHashMap<>();
                framed.put("t", "x");
                framed.put("k", k);
                framed.put("c", Seal.seal(ck, nonce, clear.getBytes(StandardCharsets.UTF_8), Seal.msgAad(sid, k)));
                framed.put("sid", sid);
                Map<String, Object> body = new LinkedHashMap<>();
                body.put("ok", true);
                body.put("reply", Json.write(framed));
                return Json.write(body);
            } catch (java.security.GeneralSecurityException e) {
                throw new IllegalStateException(e);
            }
        };
        Orders.Outcome done = Orders.outcome(reply.apply("{\"t\":\"result\",\"n\":" + n + ",\"ok\":true}"), opened, n);
        check("un result ok para este n: hecho", Boolean.TRUE.equals(done.ok));
        Orders.Outcome refused = Orders.outcome(reply.apply("{\"t\":\"result\",\"n\":" + n + ",\"ok\":false,\"error\":\"La decisión D-7 ya estaba contestada.\"}"), opened, n);
        check("un result rechazado dice por qué", Boolean.FALSE.equals(refused.ok) && "La decisión D-7 ya estaba contestada.".equals(refused.error));
        check("el result de otra orden: enviado, sin saber más", Orders.outcome(reply.apply("{\"t\":\"result\",\"n\":1,\"ok\":true}"), opened, n).ok == null);
        check("algo que no es un result: lo mismo", Orders.outcome(reply.apply("{\"t\":\"notice\"}"), opened, n).ok == null);
        check("sin respuesta del ordenador", Orders.outcome("{\"ok\":true,\"reply\":null}", opened, n).ok == null);
        check("sin clave de la casa no se cree nada", Orders.outcome(reply.apply("{\"t\":\"result\",\"n\":" + n + ",\"ok\":true}"), null, n).ok == null);

        // a decision's notice brings its answers; anything else, none
        Map<String, Object> clear = new LinkedHashMap<>();
        clear.put("t", "notice");
        clear.put("title", "Sonnet (auditor) pide un permiso");
        clear.put("text", "npm test · T-014");
        clear.put("ticket", "T-014");
        clear.put("group", "D-11");
        clear.put("level", "urgente");
        clear.put("decision", "D-11");
        clear.put("answers", Arrays.asList("Permitir", "Rechazar", 7, "Permitir"));
        clear.put("free", false);
        Notices.Notice perm = Notices.open(envelopeOf(ck, k, sid, clear), opened);
        check("un permiso trae su decisión y sus dos botones", "D-11".equals(perm.decision) && perm.answers.equals(Arrays.asList("Permitir", "Rechazar"))
            && !perm.free && sid.equals(perm.sid));
        clear.put("decision", "rm -rf");
        check("una decisión con otra forma: sin botones", Notices.open(envelopeOf(ck, k, sid, clear), opened).decision == null);
        clear.put("decision", "D-12");
        clear.put("answers", new java.util.ArrayList<>());
        check("sin respuestas ni texto libre: sin botones", Notices.open(envelopeOf(ck, k, sid, clear), opened).decision == null);
        clear.put("free", true);
        Notices.Notice question = Notices.open(envelopeOf(ck, k, sid, clear), opened);
        check("una pregunta: se contesta con texto", "D-12".equals(question.decision) && question.free);
        clear.remove("decision");
        check("un aviso sin decisión, como antes", Notices.open(envelopeOf(ck, k, sid, clear), opened).decision == null);
    }

    private static Notices.Envelope envelopeOf(byte[] ck, String k, String sid, Map<String, Object> clear) throws Exception {
        byte[] nonce = new byte[12];
        nonce[11] = 3;
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", "00000000000000000000000000000001");
        item.put("sid", sid);
        item.put("at", 1764300000L);
        item.put("k", k);
        item.put("c", Seal.seal(ck, nonce, Json.write(clear).getBytes(StandardCharsets.UTF_8), Seal.msgAad(sid, k)));
        Map<String, Object> answer = new LinkedHashMap<>();
        answer.put("notices", Arrays.asList(item));
        return Notices.list(Json.write(answer)).get(0);
    }

    // ---------------------------------------------------------------------------------------------

    private static void assets() {
        same("/ es index.html", "index.html", WebAssets.resolve("/"));
        same("/index.html", "index.html", WebAssets.resolve("/index.html"));
        same("un módulo", "views/ticket.js", WebAssets.resolve("/views/ticket.js"));
        same("barras de más", "views/ticket.js", WebAssets.resolve("//views///ticket.js"));
        same("escapes", "a b/ñ.js", WebAssets.resolve("/a%20b/%C3%B1.js"));
        for (String bad : new String[] {
            "/../index.html", "/views/../../x", "/%2e%2e/x", "/%2E%2E%2Fx", "/..%2fx", "/views/..", "/.", "/.git/config", "/.well-known/assetlinks.json",
            "/views\\..\\x", "/a%5cb", "/a%00b", "/c:/x", "/a%3ab", "/%zz", "/%4", "/%ff", "/%c3", "/ñ", "", "index.html", "views/x.js", "/a%0ab", "/a%7fb",
        }) {
            check("no sirve " + bad, WebAssets.resolve(bad) == null);
        }
        check("null no es una ruta", WebAssets.resolve(null) == null);

        same(".js", "text/javascript", WebAssets.type("app.js")[0]);
        same(".js en utf-8", "utf-8", WebAssets.type("views/ticket.js")[1]);
        same(".mjs", "text/javascript", WebAssets.type("x.mjs")[0]);
        same(".html", "text/html", WebAssets.type("index.html")[0]);
        same(".css", "text/css", WebAssets.type("style.css")[0]);
        same(".webmanifest", "application/manifest+json", WebAssets.type("manifest.webmanifest")[0]);
        same(".svg", "image/svg+xml", WebAssets.type("icons/icon.svg")[0]);
        check(".svg sin charset", WebAssets.type("icons/icon.svg")[1] == null);
        same(".woff2", "font/woff2", WebAssets.type("fuentes/Inter.woff2")[0]);
        same(".png", "image/png", WebAssets.type("icons/icon-192.png")[0]);
        same(".PNG", "image/png", WebAssets.type("X.PNG")[0]);
        same(".json", "application/json", WebAssets.type("a.json")[0]);
        same(".wasm", "application/wasm", WebAssets.type("a.wasm")[0]);
        same("desconocido", "application/octet-stream", WebAssets.type("a.xyz")[0]);
        same("sin extensión", "application/octet-stream", WebAssets.type("LICENSE")[0]);
        same("el punto de una carpeta no es extensión", "application/octet-stream", WebAssets.type("a.js/b")[0]);

        for (String path : new String[] {"/ws", "/session", "/voice", "/key", "/notices", "/health", "/f/sid/abc", "/app/version", "/app/orq.apk", "/push/key"}) {
            check("a la red: " + path, WebAssets.isNetworkPath(path));
            WebAssets.Route route = WebAssets.route("GET", path, false);
            check("ruta de red " + path, route.asset == null && route.otherwise == WebAssets.NETWORK);
            check("pero nunca como página: " + path, WebAssets.route("GET", path, true).otherwise == WebAssets.BLOCKED);
        }
        for (String path : new String[] {"/", "/app.js", "/f", "/app", "/wsx", "/keys.js", "/sessions", "/healthz", "/noticesx", "/F/x", "/pc/send", "/.well-known/assetlinks.json"}) {
            check("no es de la red: " + path, !WebAssets.isNetworkPath(path));
        }
        WebAssets.Route page = WebAssets.route("GET", "/", true);
        check("la página: del APK, y si faltara no se pide al relé", "index.html".equals(page.asset) && page.otherwise == WebAssets.BLOCKED);
        WebAssets.Route module = WebAssets.route("GET", "/views/nueva.js", false);
        check("un módulo que no está en el APK no se pide al relé", "views/nueva.js".equals(module.asset) && module.otherwise == WebAssets.NOT_FOUND);
        check("una ruta rara no existe", WebAssets.route("GET", "/../x", false).asset == null && WebAssets.route("GET", "/../x", false).otherwise == WebAssets.NOT_FOUND);
        check("POST a un archivo: 405", WebAssets.route("POST", "/app.js", false).asset == null && WebAssets.route("POST", "/app.js", false).otherwise == WebAssets.NOT_ALLOWED);
        check("HEAD a un archivo: 405", WebAssets.route("HEAD", "/", false).otherwise == WebAssets.NOT_ALLOWED);
        check("POST /session va a la red", WebAssets.route("POST", "/session", false).otherwise == WebAssets.NETWORK);
        check("POST /voice va a la red", WebAssets.route("POST", "/voice", false).otherwise == WebAssets.NETWORK);
        check("un formulario hacia el relé no se enseña", WebAssets.route("POST", "/session", true).otherwise == WebAssets.BLOCKED);
        check("Accept de una navegación", WebAssets.acceptsDocument("text/html,application/xhtml+xml,*/*;q=0.8") && WebAssets.acceptsDocument("TEXT/HTML"));
        check("Accept de fetch o de un script", !WebAssets.acceptsDocument("*/*") && !WebAssets.acceptsDocument(null) && !WebAssets.acceptsDocument("application/json"));

        Map<String, String> headers = WebAssets.headers();
        same("CSP", WebAssets.CSP, headers.get("Content-Security-Policy"));
        same("nosniff", "nosniff", headers.get("X-Content-Type-Options"));
        same("Referrer-Policy", "no-referrer", headers.get("Referrer-Policy"));
        check("la CSP no deja scripts de fuera ni en línea", WebAssets.CSP.contains("script-src 'self';") && !WebAssets.CSP.contains("unsafe"));
        check("la CSP no deja navegar ningún marco (la vista previa aislada nunca carga una dirección)", WebAssets.CSP.contains("frame-src 'none';"));
        check("el tipo no va entre las cabeceras (lo pone la vista)", !headers.containsKey("Content-Type"));
    }

    /** The app must send the page with the policy the relay sends it with. If the relay's changes, this says so. */
    private static void csp(Path http) throws Exception {
        if (!Files.isRegularFile(http)) {
            System.out.println("  (no está relay/src/http.ts: la CSP no se compara con la del relé)");
            return;
        }
        String source = new String(Files.readAllBytes(http), StandardCharsets.UTF_8);
        // `export function staticCsp(origin)`: its `return ( "…" + `…${socket}…` );`, with the socket the app allows
        int start = source.indexOf("export function staticCsp");
        int from = start < 0 ? -1 : source.indexOf("return (", start);
        int end = from < 0 ? -1 : source.indexOf(");", from);
        if (start < 0 || from < 0 || end < 0) {
            System.out.println("  (relay/src/http.ts ya no define staticCsp así: compara la CSP a mano)");
            return;
        }
        StringBuilder value = new StringBuilder();
        String text = source.substring(from + "return (".length(), end);
        char quote = 0;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (quote == 0 && (c == '"' || c == '`')) quote = c;
            else if (c == quote) quote = 0;
            else if (quote != 0) value.append(c);
        }
        same("la CSP de la app es la staticCsp del relé", value.toString().replace("${socket}", " wss:"), WebAssets.CSP);
    }

    // ---------------------------------------------------------------------------------------------

    private static final String D = "a1b2c3d4e5f6";
    private static final String S = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";

    private static Link link(String text, String extra) {
        try {
            return Link.parse(text, extra);
        } catch (Link.Bad e) {
            return null;
        }
    }

    private static String why(String text, String extra) {
        try {
            Link.parse(text, extra);
            return null;
        } catch (Link.Bad e) {
            return e.getMessage();
        }
    }

    private static void links() {
        Link qr = link("https://orq.ejemplo.net/#pair=" + D + "." + S, null);
        check("el QR", qr != null && qr.pairs());
        same("origen", "https://orq.ejemplo.net", qr.origin);
        same("lo que ve la persona", "orq.ejemplo.net", qr.host);
        same("D", D, qr.dev);
        same("S", S, qr.secret);
        same("lo que carga la vista", "https://orq.ejemplo.net/#pair=" + D + "." + S, qr.url());

        Link button = link("https://orq.ejemplo.net/", D + "." + S);
        check("el botón de la página (extra pair)", button != null && button.pairs() && button.url().equals(qr.url()));
        Link custom = link("orq://pair?relay=https%3A%2F%2Forq.ejemplo.net&pair=" + D + "." + S, null);
        check("orq://pair", custom != null && custom.pairs());
        same("origen de orq://pair", "https://orq.ejemplo.net", custom.origin);
        check("orq://pair sin escapar", link("orq://pair?relay=https://orq.ejemplo.net&pair=" + D + "." + S, null) != null);
        same("mayúsculas y puerto por defecto", "https://orq.ejemplo.net", link("HTTPS://ORQ.Ejemplo.NET:443/#pair=" + D + "." + S, null).origin);
        same("otro puerto", "https://orq.ejemplo.net:8443", link("https://orq.ejemplo.net:8443/#pair=" + D + "." + S, null).origin);
        same("y se le enseña a la persona", "orq.ejemplo.net:8443", link("https://orq.ejemplo.net:8443/#pair=" + D + "." + S, null).host);
        check("con espacios alrededor (pegado)", link("  https://orq.ejemplo.net/#pair=" + D + "." + S + "\n", null) != null);
        check("sin barra final", link("https://orq.ejemplo.net#pair=" + D + "." + S, null) != null);

        check("http se rechaza, y se dice por qué", why("http://orq.ejemplo.net/#pair=" + D + "." + S, null).contains("https://"));
        check("orq://pair hacia http se rechaza", why("orq://pair?relay=http%3A%2F%2Forq.ejemplo.net&pair=" + D + "." + S, null).contains("https://"));
        String[] bad = {
            "", "hola", "ftp://orq.ejemplo.net/#pair=" + D + "." + S, "javascript:alert(1)", "file:///sdcard/x", "intent://x#Intent;end",
            "content://x/y", "https:///#pair=" + D + "." + S, "https://#pair=" + D + "." + S,
            "https://usuario@orq.ejemplo.net/#pair=" + D + "." + S, "https://orq.ejemplo.net@evil.example/#pair=" + D + "." + S,
            "https://u:p@orq.ejemplo.net/#pair=" + D + "." + S, "https://orq.ejemplo.net/otra#pair=" + D + "." + S,
            "https://orq.ejemplo.net/a/..#pair=" + D + "." + S, "https://orq_x.ejemplo.net/#pair=" + D + "." + S,
            "https://orq..ejemplo.net/#pair=" + D + "." + S, "https://-orq.ejemplo.net/#pair=" + D + "." + S,
            "https://orq.ejemplo.net./#pair=" + D + "." + S, "https://[::1]/#pair=" + D + "." + S,
            "https://orq.ejemplo.net:0/#pair=" + D + "." + S, "https://orq.ejemplo.net:99999/#pair=" + D + "." + S,
            "https://orq.ejemplo.net:/#pair=" + D + "." + S, "https://ñandú.example/#pair=" + D + "." + S,
            "orq://otra?relay=https://orq.ejemplo.net&pair=" + D + "." + S, "orq://pair?pair=" + D + "." + S, "orq://pair?relay=https://orq.ejemplo.net",
            "orq://pair?relay=https://orq.ejemplo.net/ruta&pair=" + D + "." + S, "orq://pair?relay=orq.ejemplo.net&pair=" + D + "." + S,
            "orq://pair?relay=https://a@orq.ejemplo.net&pair=" + D + "." + S, "orq://pair?relay=%zz&pair=" + D + "." + S,
        };
        for (String text : bad) check("rechaza " + text, link(text, null) == null);
        check("null", link(null, null) == null);

        String[] codes = {
            D + S, D + "." + S + "A", D + "." + S.substring(1), "A1B2C3D4E5F6." + S, "a1b2c3d4e5f." + S, "a1b2c3d4e5f6a." + S, "g1b2c3d4e5f6." + S,
            D + "." + S.replace('A', '+'), D + "." + S.substring(0, 42) + "=", D + ".", "." + S, D + "." + S + "." + S, "",
        };
        for (String code : codes) {
            check("rechaza el código " + code, link("https://orq.ejemplo.net/#pair=" + code, null) == null);
            check("y como extra", link("https://orq.ejemplo.net/", code) == null);
            check("y en orq://", link("orq://pair?relay=https://orq.ejemplo.net&pair=" + code, null) == null);
        }
        check("el extra manda sobre el fragmento", link("https://orq.ejemplo.net/#pair=" + D + "." + S, "basura") == null);

        Link plain = link("https://orq.ejemplo.net/", null);
        check("un enlace al relé sin código no empareja", plain != null && !plain.pairs() && plain.fragment == null);
        same("y abre su raíz", "https://orq.ejemplo.net/", plain.url());
        Link ticket = link("https://orq.ejemplo.net/#ticket=9f2c41aa07b3-5e1d0c77/T-012", null);
        same("un enlace a un ticket", "ticket=9f2c41aa07b3-5e1d0c77/T-012", ticket.fragment);
        same("lo que carga", "https://orq.ejemplo.net/#ticket=9f2c41aa07b3-5e1d0c77/T-012", ticket.url());
        for (String fragment : new String[] {"ticket=corto/T-1", "ticket=9f2c41aa07b3-5e1d0c77", "ticket=9f2c41aa07b3-5e1d0c77/", "ticket=9f2c41aa07b3-5e1d0c77/../x",
            "ticket=9f2c41aa07b3-5e1d0c77/T 1", "ticket=9f2c41aa07b3-5e1d0c77/T-1&pair=x", "view=sesiones", "ticket=9f2c41aa07b3-5e1d0c77/<script>", "ticket=9f2c41aa07b3-5e1d0c77/.oculto"}) {
            check("fragmento que no pasa: " + fragment, Link.ticket(fragment) == null);
        }
        check("otro fragmento se ignora", link("https://orq.ejemplo.net/#view=sesiones", null).fragment == null);

        // which relay: one per phone, and a link never changes it
        same("sin relé: emparejar", Link.PAIR_NEW, Link.decide(null, qr));
        same("el mismo relé: emparejar de nuevo", Link.PAIR_AGAIN, Link.decide("https://orq.ejemplo.net", qr));
        same("otro relé: se rechaza", Link.PAIR_OTHER, Link.decide("https://otro.ejemplo.org", qr));
        same("un subdominio es otro relé", Link.PAIR_OTHER, Link.decide("https://cloud", qr));
        same("otro puerto es otro relé", Link.PAIR_OTHER, Link.decide("https://orq.ejemplo.net:8443", qr));
        same("el que se confirma es el que se guarda", "https://orq.ejemplo.net", qr.origin);

        // where the view is: the bridge only answers to the stored relay
        String relay = "https://orq.ejemplo.net";
        check("la página del relé", Link.sameOrigin("https://orq.ejemplo.net/", relay) && Link.sameOrigin("https://orq.ejemplo.net/#view=x", relay)
            && Link.sameOrigin("https://ORQ.ejemplo.net:443/index.html?a=1#b", relay) && Link.sameOrigin("https://orq.ejemplo.net", relay));
        for (String url : new String[] {"http://orq.ejemplo.net/", "https://orq.ejemplo.net.evil.example/", "https://evil.example/https://orq.ejemplo.net/",
            "https://orq.ejemplo.net:8443/", "https://orq.ejemplo.net@evil.example/", "https://evil.example/#https://orq.ejemplo.net/", "https://evil.example/?u=https://orq.ejemplo.net/",
            "about:blank", "data:text/html,x", "blob:https://orq.ejemplo.net/1", "file:///x", "", null}) {
            check("no es la página del relé: " + url, !Link.sameOrigin(url, relay));
        }
        check("sin relé guardado nada es de confianza", !Link.sameOrigin("https://orq.ejemplo.net/", null));
    }

    // ---------------------------------------------------------------------------------------------

    private static void bridge(Path file) throws Exception {
        Map<String, Object> door = at(load(file), "door_app");
        String rp = Json.string(door, "rp");
        String challenge = Json.string(door, "challenge");
        same("lo que firma la puerta al registrar", Json.string(door, "signed_register"), new String(Native.doorMessage("register", rp, challenge), StandardCharsets.UTF_8));
        same("lo que firma la puerta al entrar", Json.string(door, "signed_assert"), new String(Native.doorMessage("assert", rp, challenge), StandardCharsets.UTF_8));
        for (String[] bad : new String[][] {{"login", rp, challenge}, {"register", "orq.ejemplo.net\nassert", challenge}, {"register", "", challenge},
            {"assert", rp, "corto"}, {"assert", rp, challenge + "\n"}, {"assert", rp, "con espacio " + challenge}, {null, rp, challenge}, {"assert", null, challenge}, {"assert", rp, null},
            {"assert", "https://orq.ejemplo.net", challenge}}) {
            boolean refused = false;
            try {
                Native.doorMessage(bad[0], bad[1], bad[2]);
            } catch (IllegalArgumentException e) {
                refused = true;
            }
            check("la puerta no firma " + Arrays.toString(bad).replace("\n", "\\n"), refused);
        }

        // the shape the relay checks: SPKI in DER, signature in DER, ECDSA P-256 with SHA-256 (here with the JDK's own key)
        KeyPairGenerator generator = KeyPairGenerator.getInstance("EC");
        generator.initialize(new ECGenParameterSpec("secp256r1"));
        KeyPair pair = generator.generateKeyPair();
        Signature signer = Signature.getInstance("SHA256withECDSA");
        signer.initSign(pair.getPrivate());
        signer.update(Native.doorMessage("assert", rp, challenge));
        byte[] der = signer.sign();
        Signature verifier = Signature.getInstance("SHA256withECDSA");
        verifier.initVerify(java.security.KeyFactory.getInstance("EC").generatePublic(
            new java.security.spec.X509EncodedKeySpec(B64.fromUrl(B64.url(pair.getPublic().getEncoded())))));
        verifier.update(Json.string(door, "signed_assert").getBytes(StandardCharsets.UTF_8));
        check("una firma DER sobre ese texto verifica con la SPKI en base64url", der[0] == 0x30 && verifier.verify(B64.fromUrl(B64.url(der))));

        check("identificadores de petición", Native.isId("7") && Native.isId("door-1f3a") && !Native.isId("") && !Native.isId(null) && !Native.isId("a b") && !Native.isId("ñ")
            && !Native.isId(new String(new char[65]).replace('\0', 'a')));

        Map<String, Object> ok = Native.ok("d1");
        ok.put("kind", "app");
        ok.put("key_id", "00112233aabbccdd");
        ok.put("sig", "MEUCIQ");
        same("el guion de una respuesta",
            "window.dispatchEvent(new CustomEvent('orq-native',{detail:{\"id\":\"d1\",\"ok\":true,\"kind\":\"app\",\"key_id\":\"00112233aabbccdd\",\"sig\":\"MEUCIQ\"}}));",
            Native.script(ok));
        String hostile = Native.script(Native.fail("x'});alert(1);//", "canceled", "</script><script>alert('1')\u2028\"\\"));
        check("un valor hostil no sale de su cadena", !hostile.contains("alert(1)") || hostile.contains("x\\u0027});alert(1);//"));
        check("ni rompe el literal", !hostile.contains("</script>") && !hostile.contains("\u2028") && hostile.indexOf('\'', hostile.indexOf("detail:")) < 0);
        for (int i = 0; i < hostile.length(); i++) {
            if (hostile.charAt(i) > 0x7e || hostile.charAt(i) < 0x20) { check("el guion es ASCII imprimible", false); break; }
        }
        String detail = hostile.substring(hostile.indexOf("detail:") + 7, hostile.length() - 4);
        Map<String, Object> back = Json.object(detail);
        check("y el detalle se lee igual que se escribió", back != null && "x'});alert(1);//".equals(back.get("id")) && Boolean.FALSE.equals(back.get("ok"))
            && "canceled".equals(back.get("code")) && "</script><script>alert('1')\u2028\"\\".equals(back.get("error")));
    }

    // ---------------------------------------------------------------------------------------------

    private static void names() {
        same("un nombre normal", "informe.md", FileNames.clean("informe.md"));
        same("la ruta dentro de las entregas", "captura.png", FileNames.clean("T-012-adjuntos/captura.png"));
        same("con ñ y espacios", "Diseño final v2.pdf", FileNames.clean("Diseño  final\tv2.pdf"));
        same("salir de la carpeta", "passwd", FileNames.clean("../../etc/passwd"));
        same("barras de Windows", "x.txt", FileNames.clean("C:\\Users\\a\\x.txt"));
        same("solo puntos", "archivo", FileNames.clean(".."));
        same("oculto", "bashrc", FileNames.clean(".bashrc"));
        same("vacío", "archivo", FileNames.clean(""));
        same("null", "archivo", FileNames.clean(null));
        same("termina en barra", "archivo", FileNames.clean("carpeta/"));
        same("controles", "ab c.txt", FileNames.clean("a\u0000b\nc\u0007.txt"));
        same("caracteres que un PC no admite", "a_b_c_.txt", FileNames.clean("a<b>c?.txt"));
        same("el truco de la dirección de escritura", "fotoexe.jpg", FileNames.clean("foto\u202Eexe.jpg"));
        same("puntos y espacios al final", "informe", FileNames.clean("informe. . "));
        same("nombres reservados", "_nul.txt", FileNames.clean("nul.txt"));
        String longName = FileNames.clean(new String(new char[400]).replace('\0', 'a') + ".tar.gz");
        check("largo: se corta y conserva la extensión", longName.length() <= 100 && longName.endsWith(".gz"));
        check("una extensión absurda no cuenta como extensión", FileNames.clean("a." + new String(new char[300]).replace('\0', 'b')).length() <= 100);
        same("emoji entero", "\ud83d\ude00.png", FileNames.clean("\ud83d\ude00.png"));
        same("medio emoji fuera", "a.png", FileNames.clean("a\ud83d.png"));

        same("un PDF se ofrece abrir", "application/pdf", FileNames.viewable("informe.pdf", "application/pdf"));
        same("texto con su charset", "text/plain", FileNames.viewable("informe.md", "text/plain; charset=utf-8"));
        same("una imagen", "image/png", FileNames.viewable("captura.png", "IMAGE/PNG"));
        check("lo demás solo se guarda", FileNames.viewable("datos.bin", "application/octet-stream") == null);
        check("un APK no se abre, diga lo que diga su tipo", FileNames.viewable("orq.apk", "application/vnd.android.package-archive") == null
            && FileNames.viewable("orq.apk", "application/pdf") == null && FileNames.viewable("x/y.APK", "text/plain") == null);
        check("ni HTML ni SVG, aunque lleguen como texto", FileNames.viewable("pagina.html", "text/plain; charset=utf-8") == null && FileNames.viewable("dibujo.svg", "text/plain") == null);
        check("un tipo inventado", FileNames.viewable("a.txt", "text/html") == null && FileNames.viewable("a.txt", null) == null && FileNames.viewable("a.txt", "") == null);
        same("numerado", "informe (2).md", FileNames.numbered("informe.md", 2));
        same("numerado sin extensión", "informe (3)", FileNames.numbered("informe", 3));
        same("el primero es el nombre", "informe.md", FileNames.numbered("informe.md", 1));
        same("tope", 300L * 1024 * 1024, FileNames.MAX_BYTES);
    }

    private static void backoff() {
        Backoff backoff = new Backoff();
        long[] expected = {2000, 4000, 8000, 16000, 32000, 64000, 128000, 256000, 300000, 300000};
        boolean grows = true;
        for (long value : expected) grows &= backoff.next(0.5) == value;
        check("2 s, 4 s, 8 s… hasta 5 minutos", grows);
        backoff.reset();
        same("tras una respuesta buena, vuelta a empezar", 2000L, backoff.next(0.5));
        Backoff jitter = new Backoff();
        jitter.next(0.5);
        long low = jitter.next(0.0);
        Backoff other = new Backoff();
        other.next(0.5);
        long high = other.next(0.999);
        check("con un poco de azar (±20 %)", low == 3200 && high > 4700 && high <= 4800);
        check("nunca menos de 2 s", new Backoff().next(0.0) == 2000);
        same("Retry-After", 30000L, new Backoff().retryAfter("30", 0.5));
        same("Retry-After enorme: 5 minutos", 300000L, new Backoff().retryAfter("3600", 0.5));
        same("Retry-After 0: 2 s", 2000L, new Backoff().retryAfter("0", 0.5));
        same("Retry-After que no es un número", 2000L, new Backoff().retryAfter("mañana", 0.5));
        same("sin Retry-After", 2000L, new Backoff().retryAfter(null, 0.5));
        check("una respuesta vacía al instante no es una espera", Backoff.tooFast(40, 0) && !Backoff.tooFast(40, 1) && !Backoff.tooFast(49000, 0));
    }

    private static void fullScreen() {
        List<String> did = new ArrayList<>();
        // as the web view does: told that it is over, it may ask to hide before the telling returns
        FullScreen[] cycle = new FullScreen[1];
        cycle[0] = new FullScreen(new FullScreen.Screen() {
            @Override
            public void show(Object view) {
                did.add("show " + view);
            }

            @Override
            public void hide(Object view) {
                did.add("hide " + view);
            }
        });
        FullScreen full = cycle[0];
        Runnable over = () -> {
            did.add("over");
            check("un «ocultar» repetido desde dentro no hace nada", !cycle[0].leave());
        };

        check("sin vídeo, el atrás no es suyo", !full.on() && !full.leave());
        same("y no toca nada", Arrays.asList(), did);
        full.enter("video", over);
        check("entrar", full.on());
        check("salir", full.leave() && !full.on());
        same("se enseña, se quita y se avisa, una vez y en ese orden", Arrays.asList("show video", "hide video", "over"), did);
        check("salir otra vez no hace nada", !full.leave() && did.size() == 3);

        did.clear();
        full.enter("uno", over);
        full.enter("dos", () -> did.add("rechazado"));
        same("con uno puesto, al segundo se le dice que no", Arrays.asList("show uno", "rechazado"), did);
        full.leave();
        same("y el primero sigue y sale como siempre", Arrays.asList("show uno", "rechazado", "hide uno", "over"), did);
    }
}
