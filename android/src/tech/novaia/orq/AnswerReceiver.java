package tech.novaia.orq;

import android.app.RemoteInput;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

import javax.net.ssl.HttpsURLConnection;

import tech.novaia.orq.core.Link;
import tech.novaia.orq.core.Notices;
import tech.novaia.orq.core.Orders;

/**
 * A notice's button (docs/protocolo-rc.md §7): «Permitir», «Rechazar», or a reply typed into the
 * notification. The answer goes as a `decision.answer` signed and sealed here, by `POST /order`, with
 * the door's pass the open app last got: the same proof the app needs. Without a live pass, nothing is
 * sent and the notice says to open the app. Android only lets the button be pressed with the phone
 * unlocked (`setAuthenticationRequired`, Android 12+; before, the locked screen shows the notice without
 * its buttons).
 *
 * Not exported: only the notices this app posts carry intents for it.
 */
public final class AnswerReceiver extends BroadcastReceiver {
    static final String ACTION = "tech.novaia.orq.ANSWER";
    static final String EXTRA_SID = "sid";
    static final String EXTRA_DECISION = "decision";
    static final String EXTRA_ANSWER = "answer";
    static final String EXTRA_TAG = "tag";
    static final String EXTRA_FRAGMENT = "fragment";
    static final String EXTRA_TITLE = "title";
    static final String REPLY = "reply";

    private static final int CONNECT_MS = 8_000;
    /** The relay waits up to 20 s for the computer; past this the order is taken as sent, unconfirmed. */
    private static final int READ_MS = 25_000;
    private static final int MAX_BODY = 1024 * 1024;
    /** A receiver has about ten seconds: past this it lets Android go and the work goes on alone. */
    private static final long RELEASE_MS = 8_000;

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !ACTION.equals(intent.getAction())) return;
        String sid = intent.getStringExtra(EXTRA_SID);
        String decision = intent.getStringExtra(EXTRA_DECISION);
        String tag = intent.getStringExtra(EXTRA_TAG);
        String fragment = intent.getStringExtra(EXTRA_FRAGMENT);
        String title = intent.getStringExtra(EXTRA_TITLE);
        String answer = intent.getStringExtra(EXTRA_ANSWER);
        Bundle typed = RemoteInput.getResultsFromIntent(intent);
        if (typed != null && typed.getCharSequence(REPLY) != null) answer = typed.getCharSequence(REPLY).toString();
        if (answer != null) answer = answer.trim();
        if (!Link.isSid(sid) || decision == null || tag == null || answer == null || answer.isEmpty() || answer.length() > 4000) return;

        Context app = context.getApplicationContext();
        Notify.answering(app, tag, title, answer);
        PendingResult pending = goAsync();
        Handler main = new Handler(Looper.getMainLooper());
        final boolean[] released = {false};
        Runnable release = () -> {
            synchronized (released) {
                if (released[0]) return;
                released[0] = true;
            }
            pending.finish();
        };
        main.postDelayed(release, RELEASE_MS);
        final String said = answer;
        Thread thread = new Thread(() -> {
            String text;
            boolean done = false;
            try {
                Result result = send(app, sid, decision, said);
                done = result.done;
                text = result.text;
            } catch (RuntimeException e) {
                text = "No se pudo enviar. Ábrelo en la app.";
            }
            Notify.answered(app, tag, title, text, done, fragment);
            main.post(release);
        }, "orq-respuesta");
        thread.setDaemon(true);
        thread.start();
    }

    private static final class Result {
        final boolean done;
        final String text;

        Result(boolean done, String text) {
            this.done = done;
            this.text = text;
        }
    }

    private static Result send(Context context, String sid, String decision, String answer) {
        Store store = new Store(context);
        String relay = store.relay();
        String dev = store.dev();
        byte[] secret = store.secret();
        if (relay == null || dev == null || secret == null) return new Result(false, "Este teléfono no está emparejado. Ábrelo en la app.");
        try {
            String pass = store.pass();
            if (pass == null) return new Result(false, "Hace falta tu huella: ábrelo en la app para contestar.");
            String holder = Notices.bearer(dev, secret);
            Http key = call(relay + "/key", holder, null);
            if (key.status == 401) return new Result(false, "Este teléfono ya no está emparejado. Ábrelo en la app.");
            Notices.House house = key.status == 200 ? Notices.openHouse(key.body, dev, secret) : null;
            long n = store.nextOrder();
            String frame = Orders.frame(secret, sid, dev, n, Orders.answer(decision, answer), null);
            Http sent = call(relay + "/order", holder + (pass.isEmpty() ? "" : "." + pass), frame);
            if (sent.status == 401) {
                return new Result(false, sent.body != null && sent.body.contains("\"door\"")
                    ? "Hace falta tu huella: ábrelo en la app para contestar." : "Este teléfono ya no está emparejado. Ábrelo en la app.");
            }
            if (sent.status == 503) return new Result(false, "El ordenador no está conectado. Contesta cuando vuelva.");
            if (sent.status == 404) return new Result(false, "Esa sesión ya no está abierta. Ábrelo en la app.");
            if (sent.status != 200) return new Result(false, "El relé no pudo enviarlo. Prueba en la app.");
            Orders.Outcome outcome = Orders.outcome(sent.body, house, n);
            if (outcome.ok == null) return new Result(true, "Enviado: «" + answer + "». Sin confirmación todavía.");
            if (outcome.ok) return new Result(true, "Contestado: «" + answer + "».");
            return new Result(false, outcome.error);
        } catch (IOException e) {
            return new Result(false, "Sin conexión con el relé. Prueba otra vez o ábrelo en la app.");
        } catch (java.security.GeneralSecurityException e) {
            return new Result(false, "No se pudo firmar la respuesta. Ábrelo en la app.");
        } finally {
            Arrays.fill(secret, (byte) 0);
        }
    }

    private static final class Http {
        final int status;
        final String body;

        Http(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    /** GET with no body, POST with one. TLS with the system's trust store, no redirects. */
    private static Http call(String url, String credential, String json) throws IOException {
        URLConnection plain = new URL(url).openConnection();
        if (!(plain instanceof HttpsURLConnection)) throw new IOException("not https");
        HttpsURLConnection connection = (HttpsURLConnection) plain;
        try {
            connection.setConnectTimeout(CONNECT_MS);
            connection.setReadTimeout(READ_MS);
            connection.setInstanceFollowRedirects(false); // the credential goes to the relay and nowhere else
            connection.setUseCaches(false);
            connection.setRequestProperty("Authorization", "Bearer " + credential);
            connection.setRequestProperty("Accept", "application/json");
            if (json != null) {
                byte[] bytes = json.getBytes(StandardCharsets.UTF_8);
                connection.setRequestMethod("POST");
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(bytes.length);
                connection.setRequestProperty("Content-Type", "application/json");
                try (OutputStream out = connection.getOutputStream()) {
                    out.write(bytes);
                }
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            String body = null;
            if (stream != null) {
                try (InputStream in = stream) {
                    ByteArrayOutputStream out = new ByteArrayOutputStream();
                    byte[] buffer = new byte[8192];
                    int read;
                    while ((read = in.read(buffer)) != -1) {
                        if (out.size() + read > MAX_BODY) throw new IOException("too large");
                        out.write(buffer, 0, read);
                    }
                    body = new String(out.toByteArray(), StandardCharsets.UTF_8);
                }
            }
            return new Http(status, body);
        } finally {
            connection.disconnect();
        }
    }
}
