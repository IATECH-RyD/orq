package tech.novaia.orq;

import android.Manifest;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.speech.RecognitionListener;
import android.speech.RecognitionSupport;
import android.speech.RecognitionSupportCallback;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.function.Consumer;

/**
 * Dictation with the phone's own speech recognition: on Android devices with an on-device model, the
 * same local recognition that Gboard's voice typing uses, so the audio never leaves the phone and the text
 * shows while the person speaks. The web view's microphone (and the relay's Whisper) stays for browsers.
 *
 * Main thread only, as Android's recognizer wants. One dictation at a time. Events to the page, all with
 * `kind: "dictation"` and the id the page gave: `{state: "listening"}`, `{level: 0..1}`, `{text, final:
 * false}` while it hears, and at the end `{ok: true, text, final: true}` or `{ok: false, error}`.
 */
final class Dictation {
    static final int ASK = 3;

    private final MainActivity app;
    private SpeechRecognizer recognizer;
    private String id;
    private Consumer<Map<String, Object>> emit;
    /** What earlier segments said (a segmented session sends each pause as its own result). */
    private final StringBuilder heard = new StringBuilder();
    private String waitingId;
    /** Whether the recognizer listening now is the on-device one, and whether the fallback was used. */
    private boolean onDevice;
    private boolean triedOnline;

    Dictation(MainActivity app) {
        this.app = app;
    }

    /** "device": recognition on the phone. "online": the phone's recognition service, which may use the network. "none". */
    static String kind(MainActivity app) {
        if (Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(app)) return "device";
        return SpeechRecognizer.isRecognitionAvailable(app) ? "online" : "none";
    }

    void start(String id, Consumer<Map<String, Object>> emit) {
        cancel();
        this.emit = emit;
        if (app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            waitingId = id;
            app.requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, ASK);
            return;
        }
        begin(id);
    }

    /** The answer to the microphone permission asked in {@link #start}. */
    void permitted(boolean granted) {
        String waiting = waitingId;
        waitingId = null;
        if (waiting == null) return;
        if (granted) begin(waiting);
        else finish(waiting, false, null, "La app no tiene permiso para usar el micrófono. Dáselo en los ajustes de Android.");
    }

    private void begin(String id) {
        String kind = kind(app);
        if ("none".equals(kind)) {
            finish(id, false, null, "Este teléfono no tiene reconocimiento de voz.");
            return;
        }
        this.id = id;
        heard.setLength(0);
        triedOnline = false;
        if ("device".equals(kind) && Build.VERSION.SDK_INT >= 33) choose(id);
        else listen(id, "device".equals(kind), language());
    }

    /**
     * Android 13+: asks the on-device recognizer which languages it has before listening. The phone's
     * language may be es-CL while the model installed is es-US or es-ES: asking for the exact tag gives
     * ERROR_LANGUAGE_UNAVAILABLE even with Spanish downloaded, which is what kept the microphone failing.
     * Any installed Spanish serves; with none, the phone's normal recognition listens and the download
     * of an on-device Spanish is asked for in the background, for next time.
     */
    private void choose(String which) {
        String wanted = language();
        SpeechRecognizer probe;
        try {
            probe = SpeechRecognizer.createOnDeviceSpeechRecognizer(app);
        } catch (RuntimeException e) {
            listen(which, false, wanted);
            return;
        }
        probe.checkRecognitionSupport(intent(wanted), app.getMainExecutor(), new RecognitionSupportCallback() {
            @Override public void onSupportResult(RecognitionSupport support) {
                probe.destroy();
                if (!which.equals(id)) return; // cancelled or replaced meanwhile
                String installed = pick(support.getInstalledOnDeviceLanguages(), wanted);
                if (installed != null) {
                    listen(which, true, installed);
                    return;
                }
                String later = pick(support.getSupportedOnDeviceLanguages(), wanted);
                if (later != null) download(later);
                listen(which, false, wanted);
            }

            @Override public void onError(int error) {
                probe.destroy();
                if (which.equals(id)) listen(which, false, wanted);
            }
        });
    }

    /** The language to use among `have`: the one asked for, or else any Spanish. */
    static String pick(List<String> have, String wanted) {
        if (have == null || have.isEmpty()) return null;
        String prefix = wanted.split("-")[0].toLowerCase(Locale.ROOT);
        String any = null;
        for (String tag : have) {
            if (tag == null) continue;
            if (tag.equalsIgnoreCase(wanted)) return tag;
            if (any == null && tag.toLowerCase(Locale.ROOT).replace('_', '-').startsWith(prefix + "-")) any = tag;
            if (any == null && tag.equalsIgnoreCase(prefix)) any = tag;
        }
        return any;
    }

    private void download(String language) {
        if (Build.VERSION.SDK_INT < 33) return;
        try {
            SpeechRecognizer fetch = SpeechRecognizer.createOnDeviceSpeechRecognizer(app);
            fetch.triggerModelDownload(intent(language));
            fetch.destroy();
        } catch (RuntimeException ignored) {
            // the download is a courtesy for next time: the dictation goes on without it
        }
    }

    private void listen(String which, boolean device, String language) {
        if (recognizer != null) recognizer.destroy();
        onDevice = device && Build.VERSION.SDK_INT >= 31;
        recognizer = onDevice
            ? SpeechRecognizer.createOnDeviceSpeechRecognizer(app)
            : SpeechRecognizer.createSpeechRecognizer(app);
        recognizer.setRecognitionListener(new Listener());
        try {
            recognizer.startListening(intent(language));
        } catch (RuntimeException e) {
            finish(which, false, null, "No se pudo empezar el dictado.");
        }
    }

    private static Intent intent(String language) {
        Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, language);
        intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
        intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        if (Build.VERSION.SDK_INT >= 33) {
            // one session that goes on through pauses: it ends when the person taps again, or after 10 s of silence
            intent.putExtra(RecognizerIntent.EXTRA_SEGMENTED_SESSION, RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS);
            intent.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 10_000L);
        }
        return intent;
    }

    private static String language() {
        Locale locale = Locale.getDefault();
        return "es".equals(locale.getLanguage()) ? locale.toLanguageTag() : "es-ES";
    }

    /** The person tapped again: what was heard so far comes as the final text. */
    void stop() {
        if (recognizer != null) recognizer.stopListening();
    }

    /** Drops it without a word (the field is gone, the app is closing). */
    void cancel() {
        waitingId = null;
        if (recognizer != null) {
            recognizer.cancel();
            recognizer.destroy();
        }
        recognizer = null;
        id = null;
    }

    private void finish(String which, boolean ok, String text, String error) {
        Map<String, Object> detail = event(which);
        detail.put("ok", ok);
        detail.put("final", Boolean.TRUE);
        if (text != null) detail.put("text", text);
        if (error != null) detail.put("error", error);
        if (recognizer != null) recognizer.destroy();
        recognizer = null;
        id = null;
        if (emit != null) emit.accept(detail);
    }

    private Map<String, Object> event(String which) {
        Map<String, Object> detail = new LinkedHashMap<>();
        detail.put("id", which);
        detail.put("kind", "dictation");
        return detail;
    }

    private void tell(String key, Object value) {
        if (id == null || emit == null) return;
        Map<String, Object> detail = event(id);
        detail.put("ok", Boolean.TRUE);
        detail.put(key, value);
        emit.accept(detail);
    }

    private static String first(Bundle results) {
        ArrayList<String> said = results == null ? null : results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        return said == null || said.isEmpty() || said.get(0) == null ? "" : said.get(0).trim();
    }

    private String joined(String last) {
        String before = heard.toString().trim();
        if (last.isEmpty()) return before;
        return before.isEmpty() ? last : before + " " + last;
    }

    static String message(int error) {
        switch (error) {
            case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS:
                return "La app no tiene permiso para usar el micrófono. Dáselo en los ajustes de Android.";
            case SpeechRecognizer.ERROR_AUDIO:
                return "No se pudo abrir el micrófono: puede que otra app lo esté usando o que esté bloqueado en los ajustes rápidos.";
            case SpeechRecognizer.ERROR_NO_MATCH:
            case SpeechRecognizer.ERROR_SPEECH_TIMEOUT:
                return "No se oyó nada.";
            case SpeechRecognizer.ERROR_RECOGNIZER_BUSY:
                return "El reconocimiento de voz está ocupado. Prueba otra vez.";
            case SpeechRecognizer.ERROR_NETWORK:
            case SpeechRecognizer.ERROR_NETWORK_TIMEOUT:
                return "El dictado necesita conexión y no la tiene.";
            case 12: // ERROR_LANGUAGE_NOT_SUPPORTED (Android 12)
            case 13: // ERROR_LANGUAGE_UNAVAILABLE (Android 12)
                return "El reconocimiento de voz del teléfono no tiene el español (" + language() + "). Revisa Ajustes › Sistema › Idiomas › Reconocimiento de voz en el dispositivo.";
            default:
                return "El dictado falló (código " + error + ").";
        }
    }

    /** Errors of the on-device recognizer that the phone's normal recognition may not have. */
    private static boolean fallsBack(int error) {
        return error == 12 || error == 13 // ERROR_LANGUAGE_NOT_SUPPORTED, ERROR_LANGUAGE_UNAVAILABLE
            || error == 11                // ERROR_SERVER_DISCONNECTED
            || error == SpeechRecognizer.ERROR_CLIENT
            || error == SpeechRecognizer.ERROR_SERVER;
    }

    private final class Listener implements RecognitionListener {
        @Override public void onReadyForSpeech(Bundle params) {
            tell("state", "listening");
        }

        @Override public void onBeginningOfSpeech() {}

        /** Roughly -2 (silence) to 10 dB: the level the nova follows. */
        @Override public void onRmsChanged(float rms) {
            tell("level", Math.max(0, Math.min(1, (rms + 2) / 12)));
        }

        @Override public void onBufferReceived(byte[] buffer) {}

        @Override public void onEndOfSpeech() {}

        @Override public void onError(int error) {
            String which = id;
            if (which == null) return;
            String text = heard.toString().trim();
            // the on-device model may lack this Spanish or fail to start: the phone's normal recognition, once
            if (onDevice && !triedOnline && text.isEmpty() && fallsBack(error)) {
                triedOnline = true;
                listen(which, false, language());
                return;
            }
            // silence after something was said is the end of a dictation, not a failure
            if (!text.isEmpty() && (error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT)) {
                finish(which, true, text, null);
            } else {
                finish(which, false, null, message(error));
            }
        }

        @Override public void onResults(Bundle results) {
            String which = id;
            if (which != null) finish(which, true, joined(first(results)), null);
        }

        @Override public void onPartialResults(Bundle partial) {
            String text = joined(first(partial));
            if (!text.isEmpty()) {
                Map<String, Object> detail = event(id);
                detail.put("ok", Boolean.TRUE);
                detail.put("text", text);
                detail.put("final", Boolean.FALSE);
                if (id != null && emit != null) emit.accept(detail);
            }
        }

        // Android 13+: a segmented session sends each stretch of speech here, and ends with the next one
        @Override public void onSegmentResults(Bundle segment) {
            String piece = first(segment);
            if (piece.isEmpty()) return;
            if (heard.length() > 0) heard.append(' ');
            heard.append(piece);
            tell("text", heard.toString());
        }

        @Override public void onEndOfSegmentedSession() {
            String which = id;
            if (which != null) finish(which, true, heard.toString().trim(), null);
        }

        @Override public void onEvent(int eventType, Bundle params) {}
    }
}
