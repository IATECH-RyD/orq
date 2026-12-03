package tech.novaia.orq;

import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Random;
import java.util.Set;

import javax.net.ssl.HttpsURLConnection;

import tech.novaia.orq.core.Backoff;
import tech.novaia.orq.core.Notices;

/**
 * Listens for notices without anybody else's servers (docs/protocolo-rc.md §7): it asks the relay
 * `GET /notices?wait=50` over and over, a request the relay holds until there is something. Each
 * notice arrives closed; it is opened here with the house key, which the service gets from `GET /key`
 * and opens with the phone's own key.
 *
 * It talks TLS with the system's trust store and nothing else: no certificate of its own to trust,
 * no host check relaxed. It holds no wake lock: with the phone asleep, the open request waits in the
 * kernel and the network wakes the phone when the relay answers. In deep sleep (Doze) Android cuts
 * the network of every app, and the notices arrive when it lets the phone breathe.
 */
public final class NoticeService extends Service {
    private static final int CONNECT_MS = 15_000;
    private static final int WAIT_S = 50;
    private static final int READ_MS = (WAIT_S + 15) * 1000;
    private static final int MAX_BODY = 4 * 1024 * 1024;
    private static final long KEY_RETRY_MS = 5 * 60_000;

    /** The live service, to ask it to stop or to start over; only touched on the main thread. */
    private static NoticeService live;

    private final Handler main = new Handler(Looper.getMainLooper());
    private Listener listener;
    private boolean inForeground;

    /** Whether the service should be running: the person turned it on, the phone is paired, Android shows notices. */
    static boolean wanted(Context context, Store store) {
        return store.notices() && store.relay() != null && store.hasCredentials() && Notify.enabled(context);
    }

    /**
     * Makes the service match what is stored. Main thread; from the activity (in front) or from the
     * receiver of the boot, the two moments Android lets a foreground service start.
     */
    static void sync(Context context) {
        Context app = context.getApplicationContext();
        if (wanted(app, new Store(app))) {
            if (live != null && live.inForeground) return; // already listening
            try {
                app.startForegroundService(new Intent(app, NoticeService.class));
            } catch (RuntimeException e) {
                // Android did not allow it from here (the app is not in front): the next time the app opens
            }
        } else if (live != null) {
            live.quit();
        }
    }

    /** The pairing changed while listening: start over with the new one. Main thread. */
    static void restart(Context context) {
        if (live != null) live.listen();
        else sync(context);
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        live = this;
        Notify.channels(this);
        foreground();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        foreground(); // every startForegroundService must be answered with this, also when about to stop
        if (!wanted(this, new Store(this))) {
            quit();
            return START_NOT_STICKY;
        }
        if (listener == null) listen();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (live == this) live = null;
        silence();
        super.onDestroy();
    }

    private void foreground() {
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(Notify.ID_LISTENING, Notify.listening(this), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(Notify.ID_LISTENING, Notify.listening(this));
            }
            inForeground = true;
        } catch (RuntimeException e) {
            // Android 12+ brought the service back by itself and does not let it go to the foreground from
            // the background. It keeps listening for as long as the system leaves it; opening the app fixes it.
        }
    }

    private void quit() {
        silence();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    private void silence() {
        if (listener != null) listener.stop();
        listener = null;
    }

    private void listen() {
        silence();
        Store store = new Store(this);
        String relay = store.relay();
        String dev = store.dev();
        byte[] secret = store.secret();
        if (relay == null || dev == null || secret == null) {
            // what was kept no longer opens (a restored phone): nothing to listen with until it pairs again
            store.setNotices(false);
            quit();
            return;
        }
        listener = new Listener(relay, dev, secret);
        Thread thread = new Thread(listener, "orq-avisos");
        thread.setDaemon(true);
        listener.thread = thread;
        thread.start();
    }

    /** The relay answered 401: this phone is not one of the computer's any more. */
    private void unpaired(Listener from) {
        main.post(() -> {
            if (listener != from) return;
            new Store(this).setNotices(false);
            Notify.stopped(this);
            quit();
        });
    }

    private static final class Answer {
        final int status;
        final String body;
        final String retryAfter;

        Answer(int status, String body, String retryAfter) {
            this.status = status;
            this.body = body;
            this.retryAfter = retryAfter;
        }
    }

    private final class Listener implements Runnable {
        private final String relay;
        private final String dev;
        private final byte[] secret;
        private final String bearer;
        private final Set<String> shown = new LinkedHashSet<>();
        private volatile boolean stopped;
        private volatile HttpsURLConnection open;
        Thread thread;

        Listener(String relay, String dev, byte[] secret) {
            this.relay = relay;
            this.dev = dev;
            this.secret = secret;
            this.bearer = Notices.bearer(dev, secret);
        }

        void stop() {
            stopped = true;
            if (thread != null) thread.interrupt();
            HttpsURLConnection connection = open;
            if (connection != null) {
                // closing a TLS connection writes to the network: not on the main thread
                new Thread(connection::disconnect, "orq-avisos-cierre").start();
            }
        }

        @Override
        public void run() {
            Backoff backoff = new Backoff();
            Random random = new Random();
            Notices.House house = null;
            long keyAfter = 0;
            try {
                while (!stopped) {
                    try {
                        if (house == null && SystemClock.elapsedRealtime() >= keyAfter) {
                            Answer key = get("/key", 20_000);
                            if (key.status == 401) { unpaired(this); return; }
                            house = key.status == 200 ? Notices.openHouse(key.body, dev, secret) : null;
                            // without the house key the notices still arrive, as "algo te espera"
                            if (house == null) keyAfter = SystemClock.elapsedRealtime() + KEY_RETRY_MS;
                        }
                        long asked = SystemClock.elapsedRealtime();
                        Answer answer = get("/notices?wait=" + WAIT_S, READ_MS);
                        if (stopped) return;
                        if (answer.status == 401) { unpaired(this); return; }
                        if (answer.status == 429) {
                            Thread.sleep(backoff.retryAfter(answer.retryAfter, random.nextDouble()));
                            continue;
                        }
                        List<Notices.Envelope> envelopes = answer.status == 200 ? Notices.list(answer.body) : null;
                        if (envelopes == null) { // the relay is restarting, or this network is not the house's (403)
                            Thread.sleep(backoff.next(random.nextDouble()));
                            continue;
                        }
                        boolean asKedAgain = false;
                        for (Notices.Envelope envelope : envelopes) {
                            if (!shown.add(envelope.id)) continue;
                            boolean other = house == null || (envelope.kid() != null && !envelope.kid().equals(house.kid));
                            if (other && !asKedAgain) { // the computer changed the house key (a phone was revoked)
                                asKedAgain = true;
                                Answer key = get("/key", 20_000);
                                if (key.status == 401) { unpaired(this); return; }
                                if (key.status == 200) {
                                    Notices.House fresh = Notices.openHouse(key.body, dev, secret);
                                    if (fresh != null) house = fresh;
                                }
                            }
                            Notify.show(NoticeService.this, envelope.id, Notices.open(envelope, house), envelope.at);
                        }
                        while (shown.size() > 200) shown.remove(shown.iterator().next());
                        if (Backoff.tooFast(SystemClock.elapsedRealtime() - asked, envelopes.size())) {
                            Thread.sleep(backoff.next(random.nextDouble()));
                        } else {
                            backoff.reset();
                        }
                    } catch (IOException | RuntimeException e) {
                        if (stopped) return;
                        Thread.sleep(backoff.next(random.nextDouble()));
                    }
                }
            } catch (InterruptedException e) {
                // asked to stop
            } finally {
                Arrays.fill(secret, (byte) 0);
            }
        }

        private Answer get(String path, int readMs) throws IOException {
            URLConnection plain = new URL(relay + path).openConnection();
            if (!(plain instanceof HttpsURLConnection)) throw new IOException("not https");
            HttpsURLConnection connection = (HttpsURLConnection) plain;
            open = connection;
            boolean reusable = false;
            try {
                connection.setConnectTimeout(CONNECT_MS);
                connection.setReadTimeout(readMs);
                connection.setInstanceFollowRedirects(false); // the credential goes to the relay and nowhere else
                connection.setUseCaches(false);
                connection.setRequestProperty("Authorization", "Bearer " + bearer);
                connection.setRequestProperty("Accept", "application/json");
                int status = connection.getResponseCode();
                String retryAfter = connection.getHeaderField("Retry-After");
                String body = null;
                if (status == 200) {
                    try (InputStream in = connection.getInputStream()) {
                        ByteArrayOutputStream out = new ByteArrayOutputStream();
                        byte[] buffer = new byte[8192];
                        int n;
                        while ((n = in.read(buffer)) != -1) {
                            if (out.size() + n > MAX_BODY) throw new IOException("too large");
                            out.write(buffer, 0, n);
                        }
                        body = new String(out.toByteArray(), StandardCharsets.UTF_8);
                    }
                    reusable = true; // read to the end: the next request goes over the same TLS connection
                }
                return new Answer(status, body, retryAfter);
            } finally {
                open = null;
                if (!reusable) connection.disconnect();
            }
        }
    }
}
