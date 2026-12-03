package tech.novaia.orq;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.RemoteInput;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import tech.novaia.orq.core.Notices;

/** The app's notifications: the quiet one of the service that listens, and one per notice. */
final class Notify {
    private Notify() {}

    static final String ACTION_OPEN = "tech.novaia.orq.OPEN";
    static final String EXTRA_FRAGMENT = "fragment";

    static final int ID_LISTENING = 1;
    private static final int ID_NOTICE = 2;
    private static final int ID_STOPPED = 3;

    private static final String CHANNEL_NOTICES = "te_esperan";
    /** What can wait (a question, a ticket that is ready, the Maestro's reply): no sound. */
    private static final String CHANNEL_QUIET = "pueden_esperar";
    private static final String CHANNEL_LISTENING = "escucha";
    private static final int ACCENT = 0xFF22D3EE;

    static void channels(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel notices = new NotificationChannel(CHANNEL_NOTICES, context.getString(R.string.channel_notices), NotificationManager.IMPORTANCE_HIGH);
        notices.setDescription(context.getString(R.string.channel_notices_about));
        notices.enableLights(true);
        notices.setLightColor(ACCENT);
        notices.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        manager.createNotificationChannel(notices);

        NotificationChannel quiet = new NotificationChannel(CHANNEL_QUIET, context.getString(R.string.channel_quiet), NotificationManager.IMPORTANCE_LOW);
        quiet.setDescription(context.getString(R.string.channel_quiet_about));
        quiet.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        manager.createNotificationChannel(quiet);

        NotificationChannel listening = new NotificationChannel(CHANNEL_LISTENING, context.getString(R.string.channel_listening), NotificationManager.IMPORTANCE_LOW);
        listening.setDescription(context.getString(R.string.channel_listening_about));
        listening.setShowBadge(false);
        listening.enableLights(false);
        listening.enableVibration(false);
        manager.createNotificationChannel(listening);
    }

    /** Whether Android will show anything from this app at all (the permission, or the app's switch). */
    static boolean enabled(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        return manager != null && manager.areNotificationsEnabled();
    }

    private static PendingIntent open(Context context, String fragment, int request) {
        Intent intent = new Intent(context, MainActivity.class)
            .setAction(ACTION_OPEN)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (fragment != null) intent.putExtra(EXTRA_FRAGMENT, fragment);
        return PendingIntent.getActivity(context, request, intent, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    /** "orq · escuchando avisos": what Android asks a service to show while it stays awake. */
    static Notification listening(Context context) {
        return new Notification.Builder(context, CHANNEL_LISTENING)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(ACCENT)
            .setContentTitle(context.getString(R.string.listening))
            .setOngoing(true)
            .setShowWhen(false)
            .setLocalOnly(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setContentIntent(open(context, null, 0))
            .build();
    }

    /**
     * @param outer the envelope's opaque identifier: the same notice arriving twice replaces itself
     * @param at    when the computer sent it, seconds since 1970 (0: now)
     */
    static void show(Context context, String outer, Notices.Notice notice, long at) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        int request = 16 + (outer.hashCode() & 0x3fffffff);
        // with the phone locked, only that something waits: what waits may say what the project is about
        Notification locked = new Notification.Builder(context, CHANNEL_NOTICES)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(ACCENT)
            .setContentTitle(context.getString(R.string.app))
            .setContentText(Notices.GENERIC)
            .build();
        Notification.Builder builder = new Notification.Builder(context, notice.urgent ? CHANNEL_NOTICES : CHANNEL_QUIET)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(ACCENT)
            .setContentTitle(notice.title)
            .setContentText(notice.text)
            .setStyle(new Notification.BigTextStyle().bigText(notice.text))
            .setAutoCancel(true)
            .setShowWhen(true)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setPublicVersion(locked)
            .setContentIntent(open(context, notice.fragment, request));
        if (at > 0 && at < 4_102_444_800L) builder.setWhen(at * 1000);
        String tag = notice.group != null ? notice.group : outer;
        if (notice.opened && notice.decision != null && notice.sid != null) answers(context, builder, notice, tag, request);
        // a notice with a group replaces the last one of that group: a ticket's states do not pile up
        manager.notify(tag, ID_NOTICE, builder.build());
    }

    /**
     * The buttons of a decision (2026-11-30): a permission's answers, or «Responder» with a field and
     * the question's options as suggestions. Each one only with the phone unlocked: on the locked
     * screen the notice is the public one, without buttons, and from Android 12 the system also asks for
     * the unlock before running one.
     */
    private static void answers(Context context, Notification.Builder builder, Notices.Notice notice, String tag, int request) {
        int slot = 0;
        if (!notice.free) {
            for (String answer : notice.answers) {
                if (slot == 3) break;
                Intent intent = answerIntent(context, notice, tag).putExtra(AnswerReceiver.EXTRA_ANSWER, answer);
                PendingIntent pending = PendingIntent.getBroadcast(context, request * 4 + slot++, intent,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
                builder.addAction(locked(new Notification.Action.Builder(null, answer, pending)).build());
            }
            return;
        }
        RemoteInput.Builder field = new RemoteInput.Builder(AnswerReceiver.REPLY).setLabel(context.getString(R.string.answer_hint));
        if (!notice.answers.isEmpty()) field.setChoices(notice.answers.toArray(new CharSequence[0]));
        // a reply has to be filled in by Android: this one intent must be mutable (it goes to our receiver alone)
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
        PendingIntent pending = PendingIntent.getBroadcast(context, request * 4, answerIntent(context, notice, tag), flags);
        builder.addAction(locked(new Notification.Action.Builder(null, context.getString(R.string.answer), pending)
            .addRemoteInput(field.build())).build());
    }

    private static Notification.Action.Builder locked(Notification.Action.Builder action) {
        if (Build.VERSION.SDK_INT >= 31) action.setAuthenticationRequired(true);
        return action;
    }

    private static Intent answerIntent(Context context, Notices.Notice notice, String tag) {
        return new Intent(context, AnswerReceiver.class)
            .setAction(AnswerReceiver.ACTION)
            .putExtra(AnswerReceiver.EXTRA_SID, notice.sid)
            .putExtra(AnswerReceiver.EXTRA_DECISION, notice.decision)
            .putExtra(AnswerReceiver.EXTRA_TAG, tag)
            .putExtra(AnswerReceiver.EXTRA_TITLE, notice.title)
            .putExtra(AnswerReceiver.EXTRA_FRAGMENT, notice.fragment);
    }

    /** While the answer travels: the same notice, quiet and without buttons, saying what was chosen. */
    static void answering(Context context, String tag, String title, String answer) {
        replace(context, tag, title, "Enviando «" + answer + "»…", null, false);
    }

    /** How it ended. Done: it goes away by itself in a few seconds. Not done: it stays, and opens the app. */
    static void answered(Context context, String tag, String title, String text, boolean done, String fragment) {
        replace(context, tag, title, text, fragment, done);
    }

    private static void replace(Context context, String tag, String title, String text, String fragment, boolean done) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        Notification.Builder builder = new Notification.Builder(context, CHANNEL_QUIET)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(ACCENT)
            .setContentTitle(title != null ? title : context.getString(R.string.app))
            .setContentText(text)
            .setStyle(new Notification.BigTextStyle().bigText(text))
            .setOnlyAlertOnce(true)
            .setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(open(context, fragment, 16 + (tag.hashCode() & 0x3fffffff)));
        if (done) builder.setTimeoutAfter(6_000);
        manager.notify(tag, ID_NOTICE, builder.build());
    }

    /** The relay no longer knows this phone: say it once, instead of going silent without a word. */
    static void stopped(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager == null) return;
        String text = context.getString(R.string.notices_unpaired);
        manager.notify(ID_STOPPED, new Notification.Builder(context, CHANNEL_NOTICES)
            .setSmallIcon(R.drawable.ic_notice)
            .setColor(ACCENT)
            .setContentTitle(context.getString(R.string.app))
            .setContentText(text)
            .setStyle(new Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .setContentIntent(open(context, null, 1))
            .build());
    }

    static void clear(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (manager != null) manager.cancelAll();
    }
}
