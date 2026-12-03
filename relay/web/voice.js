// Voice (protocol §8): tap to record, tap again to stop; the text goes to the input box for the person
// to review. Nothing is sent to the Maestro from here. Inside the Android app, the phone's own speech
// recognition writes while the person speaks (on Android with an on-device model it runs on the phone). Elsewhere
// the relay turns the audio into text, and without a voice service there, the browser's recognition.

import { S } from './state.js';
import { h, icon } from './dom.js';
import { toast } from './ui.js';
import { hear } from './nova.js';
import * as native from './native.js';

const MAX_SECONDS = 120;
const TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'];

const Recognition = () => window.SpeechRecognition || window.webkitSpeechRecognition || null;
const canRecord = () => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);

/** `native`: the phone's recognition, in the app. `relay`: record and send to `/voice`. `browser`: the
 * browser's recognition. null: no microphone. */
export function voiceMode() {
  if (S.demo) return 'demo';
  if (native.dictation()) return 'native';
  if (S.voice && canRecord()) return 'relay';
  if (Recognition()) return 'browser';
  return null;
}

/**
 * A microphone controller. `onState(state, info)`: none | idle | recording | working, with the elapsed
 * time while recording. `onText(text, final)`: what was heard; partial results come with `final` false.
 * `alive()`, if given: false once the field it writes to is gone, and then the recording is dropped.
 */
export function createVoice(net, { onText, onState, alive = null }) {
  let state = 'idle';
  let recorder = null;
  let stream = null;
  let chunks = [];
  let recognition = null;
  let dictating = null;
  let timer = 0;
  let started = 0;
  let disposed = false;

  let meter = null;

  function set(next, info) {
    state = next;
    if (next !== 'recording') deaf();
    if (!disposed) onState(next, info);
  }

  /**
   * While it records, the nova follows the voice: the level of the microphone when there is a
   * stream to measure, a made-up murmur when the browser (or the demo) is the one listening.
   */
  function listen(media) {
    deaf();
    let audio = null;
    let analyser = null;
    let samples = null;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (media && Ctx) {
        audio = new Ctx();
        analyser = audio.createAnalyser();
        analyser.fftSize = 512;
        audio.createMediaStreamSource(media).connect(analyser);
        samples = new Uint8Array(analyser.fftSize);
      }
    } catch {
      analyser = null;
    }
    const since = performance.now();
    const read = () => {
      if (!analyser) {
        const t = (performance.now() - since) / 1000;
        hear(0.34 + 0.3 * Math.sin(t * 5.1) * Math.sin(t * 1.7) + 0.12 * Math.sin(t * 13));
        return;
      }
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (const v of samples) sum += ((v - 128) / 128) ** 2;
      hear(Math.min(1, Math.sqrt(sum / samples.length) * 4.5));
    };
    read();
    meter = { id: setInterval(read, 66), audio };
  }

  function deaf() {
    if (!meter) return;
    clearInterval(meter.id);
    if (meter.audio) meter.audio.close().catch(() => {});
    meter = null;
    hear(null);
  }

  function clock() {
    clearInterval(timer);
    started = Date.now();
    const tick = () => {
      if (alive && !alive()) {
        dispose();
        return;
      }
      const t = Math.floor((Date.now() - started) / 1000);
      if (state === 'recording') onState('recording', `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`);
      if (t >= MAX_SECONDS) stop();
    };
    tick();
    timer = setInterval(tick, 500);
  }

  function release() {
    clearInterval(timer);
    if (stream) for (const track of stream.getTracks()) track.stop();
    stream = null;
    recorder = null;
  }

  function reset() {
    set(voiceMode() ? 'idle' : 'none');
  }

  async function startRelay() {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      const name = (err && err.name) || 'Error';
      toast(name === 'NotAllowedError' ? 'El navegador no tiene permiso para usar el micrófono.'
        : name === 'NotReadableError' ? 'No se pudo abrir el micrófono: puede que otra app lo esté usando o que esté bloqueado en los ajustes rápidos.'
          : `No se pudo abrir el micrófono (${name}).`, { kind: 'error' });
      reset();
      return;
    }
    const type = TYPES.find((t) => MediaRecorder.isTypeSupported(t)) || '';
    chunks = [];
    recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    recorder.ondataavailable = (e) => {
      if (e.data && e.data.size) chunks.push(e.data);
    };
    recorder.onstop = async () => {
      const mime = (recorder && recorder.mimeType) || type || 'audio/webm';
      const blob = new Blob(chunks, { type: mime.split(';')[0] });
      release();
      if (disposed) return;
      if (blob.size < 800) {
        toast('No se grabó nada.', { kind: 'info' });
        reset();
        return;
      }
      set('working');
      try {
        const text = (await net.voice(blob)).trim();
        if (text) onText(text, true);
        else toast('No se entendió nada en el audio.', { kind: 'info' });
      } catch (err) {
        if (err.code === 'voice') {
          // No voice service now: from here on, the browser's recognition, if there is one.
          S.voice = false;
          toast(Recognition() ? 'La voz del servidor no está disponible. Toca otra vez para dictar con el navegador.' : err.message, { kind: 'error' });
        } else {
          toast(err.message, { kind: 'error' });
        }
      }
      reset();
    };
    recorder.start();
    set('recording', '0:00');
    listen(stream);
    clock();
  }

  function startBrowser() {
    const Ctor = Recognition();
    recognition = new Ctor();
    recognition.lang = /^es\b/i.test(navigator.language || '') ? navigator.language : 'es-ES';
    recognition.interimResults = true;
    recognition.continuous = true;
    let heard = '';
    recognition.onresult = (event) => {
      let partial = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const piece = event.results[i][0].transcript;
        if (event.results[i].isFinal) heard += piece;
        else partial += piece;
      }
      onText((heard + partial).trim(), false);
    };
    recognition.onerror = (event) => {
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') toast('El navegador no tiene permiso para usar el micrófono.', { kind: 'error' });
      else if (event.error !== 'aborted' && event.error !== 'no-speech') toast('El dictado del navegador falló.', { kind: 'error' });
    };
    recognition.onend = () => {
      clearInterval(timer);
      recognition = null;
      if (heard.trim()) onText(heard.trim(), true);
      reset();
    };
    try {
      recognition.start();
    } catch {
      recognition = null;
      reset();
      return;
    }
    set('recording', '0:00');
    listen(null);
    clock();
  }

  /** The phone's recognition: the text shows while the person speaks, and the nova follows the voice. */
  function startNative() {
    set('recording', '0:00');
    clock();
    let level = 0;
    dictating = native.dictate((d) => {
      if (disposed) return;
      if (typeof d.level === 'number') {
        level = d.level;
        hear(level);
        return;
      }
      if (typeof d.text === 'string' && !d.final) {
        if (d.text) onText(d.text, false);
        return;
      }
      if (!d.final) return;
      dictating = null;
      clearInterval(timer);
      if (d.ok && d.text) onText(d.text, true);
      else if (!d.ok) toast(d.error || 'El dictado falló.', { kind: 'error' });
      reset();
    });
    hear(0.2);
  }

  function startDemo() {
    set('recording', '0:00');
    listen(null);
    clock();
  }

  function stop() {
    clearInterval(timer);
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    else if (dictating) {
      set('working');
      const ending = dictating;
      ending.stop();
      // the phone owes a final answer; if it never comes, the button does not stay stuck
      setTimeout(() => {
        if (dictating !== ending) return;
        ending.cancel();
        dictating = null;
        reset();
      }, 8000);
    } else if (recognition) recognition.stop();
    else if (S.demo && state === 'recording') {
      set('working');
      net.voice(null).then((text) => {
        if (!disposed) onText(text, true);
        reset();
      });
    }
  }

  reset();

  return {
    toggle() {
      if (state === 'recording') {
        stop();
        return;
      }
      if (state !== 'idle') return;
      const mode = voiceMode();
      if (mode === 'native') startNative();
      else if (mode === 'relay') startRelay();
      else if (mode === 'browser') startBrowser();
      else if (mode === 'demo') startDemo();
    },
    refresh: reset,
    dispose,
  };

  function dispose() {
    disposed = true;
    deaf();
    clearInterval(timer);
    if (recorder && recorder.state !== 'inactive') {
      recorder.onstop = null;
      recorder.stop();
    }
    if (recognition) {
      recognition.onend = null;
      recognition.abort();
    }
    if (dictating) {
      dictating.cancel();
      dictating = null;
    }
    release();
  }
}

// -- a microphone next to any text field ----------------------------------

let shared = null;

/** The connection the field microphones send their audio through (set once, when the app starts). */
export function useNet(net) {
  shared = net;
}

/**
 * A round microphone button for a text field: what is dictated is added after what the field has,
 * for the person to review before sending. Hidden when there is no way to dictate. The recording is
 * dropped if the field leaves the page (a closed dialog). `.dispose()` stops it at once.
 */
export function micButton(field) {
  const btn = h('button', { type: 'button', class: 'round mic', 'aria-label': 'Dictar', title: 'Dictar', hidden: true, data: { hears: '1' } }, icon('mic'));
  let base = '';
  const voice = createVoice(shared, {
    alive: () => btn.isConnected,
    onText(text, final) {
      if (!field.isConnected) return;
      field.value = ((base ? base + ' ' : '') + text).slice(0, field.maxLength > 0 ? field.maxLength : undefined);
      field.dispatchEvent(new Event('input'));
      if (final) field.focus({ preventScroll: true });
    },
    onState(state) {
      btn.dataset.state = state;
      btn.hidden = state === 'none' || !shared;
      btn.setAttribute('aria-label', state === 'recording' ? 'Parar de grabar' : state === 'working' ? 'Transcribiendo' : 'Dictar');
      btn.title = btn.getAttribute('aria-label');
    },
  });
  btn.addEventListener('click', () => {
    if (btn.dataset.state === 'idle') base = field.value.trim();
    voice.toggle();
  });
  btn.dispose = voice.dispose;
  return btn;
}

/** The field and its microphone side by side. */
export function withMic(field) {
  const mic = micButton(field);
  return h('div', { class: 'field-mic' }, field, mic);
}

// -- reading replies aloud ------------------------------------------------

export function speak(text) {
  if (!('speechSynthesis' in window) || !text) return;
  try {
    const say = new SpeechSynthesisUtterance(String(text).slice(0, 1800));
    say.lang = /^es\b/i.test(navigator.language || '') ? navigator.language : 'es-ES';
    const voice = speechSynthesis.getVoices().find((v) => v.lang === say.lang) || speechSynthesis.getVoices().find((v) => /^es/i.test(v.lang));
    if (voice) say.voice = voice;
    speechSynthesis.speak(say);
  } catch { /* no voice: stay silent */ }
}

export function hush() {
  try {
    if ('speechSynthesis' in window) speechSynthesis.cancel();
  } catch { /* nothing was speaking */ }
}
