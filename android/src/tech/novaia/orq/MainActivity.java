package tech.novaia.orq;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.content.res.AssetManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.Settings;
import android.text.InputType;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.text.style.TypefaceSpan;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.webkit.ConsoleMessage;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.webkit.HttpAuthHandler;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.ServiceWorkerWebSettings;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

import tech.novaia.orq.core.FullScreen;
import tech.novaia.orq.core.Link;
import tech.novaia.orq.core.Native;
import tech.novaia.orq.core.WebAssets;

/**
 * The whole app on screen: one activity with one web view.
 *
 * The view opens `https://<relay>/`, the real origin, so cookies, the WebSocket's origin check and
 * WebCrypto behave exactly as in a browser. But the page and every script of it are answered from the
 * APK's assets (see {@link WebAssets}): the relay never gets to send the code that handles the keys.
 * The view shows that origin and nothing else, ever.
 *
 * Until the phone is paired there is no web view at all, only a native screen that explains how to
 * pair. A pairing link is never trusted without the person saying yes to the relay's name.
 */
public final class MainActivity extends Activity {
    private static final int ASK_MICROPHONE = 1;
    private static final int ASK_NOTICES = 2;
    private static final String STATE_URL = "url";

    /** The first WebView whose safe-area insets cover the system bars on every edge, whatever its size (see {@link #edgeToEdge}). */
    private static final int WEBVIEW_WITH_INSETS = 144;

    private static final int INK = 0xFF080B10;
    private static final int SURFACE = 0xFF10151E;
    private static final int LINE = 0x38EAF0F7;
    private static final int TEXT = 0xFFEAF0F7;
    private static final int MUTED = 0xFF8695AA;
    private static final int ACCENT = 0xFF22D3EE;
    private static final int ICE = 0xFFC9F6FD;
    private static final int ERROR = 0xFFFB7185;

    /** Whether this process ever created a web view: after that, its folder is not to be deleted under it. */
    private static boolean webViewStarted;

    private Store store;
    private Door door;
    private Saver saver;
    private Dictation dictation;
    private Bridge bridge;
    private boolean debuggable;
    private boolean edgeToEdge;

    private FrameLayout root;
    private FrameLayout webHolder;
    private WebView web;
    private View pairScreen;
    private EditText pairField;
    private TextView pairError;
    private AlertDialog dialog;
    /** The page's video over the whole screen (see {@link OverEverything}). */
    private final FullScreen fullScreen = new FullScreen(new OverEverything());

    /** The paired relay's origin. Read by the web view's own threads. */
    private volatile String relay;
    /** Where the main frame of the view is. */
    private volatile String pageUrl;

    private PermissionRequest microphoneRequest;
    private long noticesAsked;
    private long[] crashes = new long[0];

    // ---- life ---------------------------------------------------------------------------------------

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        store = new Store(this);
        door = new Door(this, store);
        saver = new Saver(this);
        dictation = new Dictation(this);
        bridge = new Bridge(this, store, door, saver, dictation);
        debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        relay = store.relay();

        if (relay == null && store.wipe() && !webViewStarted) {
            // «Olvidar» already cleared the view's data through its own doors; with no view alive yet, remove
            // the folder itself too, so that nothing of the old pairing is left on disk
            delete(new File(getApplicationInfo().dataDir, "app_webview"));
            delete(new File(getCacheDir(), "WebView"));
            store.setWipe(false);
        }

        Window window = getWindow();
        applyCapture();
        edgeToEdge = Build.VERSION.SDK_INT >= 30 && webViewVersion() >= WEBVIEW_WITH_INSETS;
        if (edgeToEdge) drawBehindBars(window);

        root = new FrameLayout(this);
        root.setBackgroundColor(INK);
        setContentView(root);
        Notify.channels(this);

        if (relay != null) showWeb(restored(state));
        else showPair();
        if (state == null) handle(getIntent());
        NoticeService.sync(this);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        handle(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        NoticeService.sync(this); // the person may have come back from Android's settings
    }

    @Override
    protected void onPause() {
        fullScreen.leave(); // coming back finds the app as usual, with its bars
        dictation.cancel(); // the microphone is not kept open behind another app
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onStop() {
        CookieManager.getInstance().flush();
        super.onStop();
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        String url = pageUrl;
        if (url != null && trusted() && !url.contains("pair=")) state.putString(STATE_URL, url);
    }

    @Override
    protected void onDestroy() {
        if (dialog != null) dialog.dismiss();
        dialog = null;
        door.cancel();
        dictation.cancel();
        saver.abandonAll();
        destroyWeb();
        super.onDestroy();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (fullScreen.leave()) return; // back leaves the video, and nothing else
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    /** Where the view was when Android put the app away, if that is still a screen of the paired relay. */
    private String restored(Bundle state) {
        String url = state == null ? null : state.getString(STATE_URL);
        if (url != null && Link.sameOrigin(url, relay) && !url.contains("pair=")) return url;
        return relay + "/";
    }

    private static void delete(File file) {
        File[] inside = file.listFiles();
        if (inside != null) for (File one : inside) delete(one);
        file.delete();
    }

    // ---- window -------------------------------------------------------------------------------------

    private static int webViewVersion() {
        try {
            PackageInfo provider = WebView.getCurrentWebViewPackage();
            String name = provider == null ? null : provider.versionName;
            int dot = name == null ? -1 : name.indexOf('.');
            return dot <= 0 ? 0 : Integer.parseInt(name.substring(0, dot));
        } catch (RuntimeException e) {
            return 0;
        }
    }

    /**
     * Edge to edge: the page draws under the status and navigation bars and the notch, and keeps its
     * own controls clear of them with `env(safe-area-inset-*)`.
     *
     * Only where the phone's WebView reports those insets for the bars as well as the notch whatever
     * the view's size (version 144 on; from 136 only for a view that fills the window, which this one
     * stops doing while the keyboard is up). On anything older, and on Android 9 and 10, the window
     * keeps the classic layout: bars in ink and the page between them, where every inset is zero and
     * that is the truth.
     */
    private static void drawBehindBars(Window window) {
        window.setDecorFitsSystemWindows(false);
        window.setStatusBarColor(Color.TRANSPARENT);
        window.setNavigationBarColor(Color.TRANSPARENT);
        window.setStatusBarContrastEnforced(false);
        window.setNavigationBarContrastEnforced(false);
        WindowManager.LayoutParams attributes = window.getAttributes();
        attributes.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
        window.setAttributes(attributes);
    }

    /**
     * The keyboard is the app's business: the holder shrinks by its height, so the page is laid out
     * again in what is left (what the client asks for with `interactive-widget=resizes-content`). The
     * view is then told there is no keyboard, and nothing over its bottom edge, so that it does not
     * make room a second time.
     */
    private WindowInsets holderInsets(View holder, WindowInsets insets) {
        Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
        boolean up = insets.isVisible(WindowInsets.Type.ime()) && keyboard.bottom > 0;
        holder.setPadding(0, 0, 0, up ? keyboard.bottom : 0);
        WindowInsets.Builder told = new WindowInsets.Builder(insets).setInsets(WindowInsets.Type.ime(), Insets.NONE);
        if (up) {
            int[] below = {WindowInsets.Type.navigationBars(), WindowInsets.Type.tappableElement(),
                WindowInsets.Type.systemGestures(), WindowInsets.Type.mandatorySystemGestures()};
            for (int type : below) {
                Insets was = insets.getInsets(type);
                told.setInsets(type, Insets.of(was.left, was.top, was.right, 0));
            }
        }
        return told.build();
    }

    /** The native screen simply stays inside everything: bars, notch and keyboard. */
    private static WindowInsets paddedInsets(View view, WindowInsets insets) {
        Insets all = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
        view.setPadding(all.left, all.top, all.right, all.bottom);
        return insets;
    }

    // ---- the video over the whole screen ------------------------------------------------------------

    /**
     * What the video player's full screen button asks for: the view the web view hands over, on top of
     * the whole window, with the system bars away (a swipe from an edge shows them for a moment). It
     * goes on the window itself, not on the content, so that neither layout of {@link #edgeToEdge}
     * leaves a margin around it. {@link FullScreen} says when.
     */
    private final class OverEverything implements FullScreen.Screen {
        private int orientation;
        private int cutout;
        /** The bars as they were: the behaviour from Android 11 on, the decor's flags before. */
        private int bars;

        @Override
        @SuppressWarnings("deprecation")
        public void show(Object shown) {
            View view = (View) shown;
            view.setBackgroundColor(Color.BLACK);
            Window window = getWindow();
            ((ViewGroup) window.getDecorView()).addView(view, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

            WindowManager.LayoutParams attributes = window.getAttributes();
            cutout = attributes.layoutInDisplayCutoutMode;
            attributes.layoutInDisplayCutoutMode = Build.VERSION.SDK_INT >= 30
                ? WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
                : WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(attributes);

            // an activity held upright may turn while the video is on; one that is not held is left alone
            orientation = getRequestedOrientation();
            if (upright(orientation)) setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_FULL_USER);

            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController controller = window.getInsetsController();
                if (controller != null) bars = controller.getSystemBarsBehavior();
            } else {
                bars = window.getDecorView().getSystemUiVisibility();
            }
            immerse();
        }

        @Override
        @SuppressWarnings("deprecation")
        public void hide(Object shown) {
            Window window = getWindow();
            ((ViewGroup) window.getDecorView()).removeView((View) shown);

            WindowManager.LayoutParams attributes = window.getAttributes();
            attributes.layoutInDisplayCutoutMode = cutout;
            window.setAttributes(attributes);
            if (upright(orientation)) setRequestedOrientation(orientation);

            if (Build.VERSION.SDK_INT >= 30) {
                WindowInsetsController controller = window.getInsetsController();
                if (controller != null) {
                    controller.show(WindowInsets.Type.systemBars());
                    controller.setSystemBarsBehavior(bars);
                }
            } else {
                window.getDecorView().setSystemUiVisibility(bars);
            }
        }
    }

    private static boolean upright(int orientation) {
        return orientation == ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
            || orientation == ActivityInfo.SCREEN_ORIENTATION_SENSOR_PORTRAIT
            || orientation == ActivityInfo.SCREEN_ORIENTATION_USER_PORTRAIT
            || orientation == ActivityInfo.SCREEN_ORIENTATION_REVERSE_PORTRAIT;
    }

    /** The system bars away. */
    @SuppressWarnings("deprecation")
    private void immerse() {
        Window window = getWindow();
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController controller = window.getInsetsController();
            if (controller == null) return;
            controller.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            controller.hide(WindowInsets.Type.systemBars());
        } else {
            window.getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        }
    }

    @Override
    public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (focused && fullScreen.on()) immerse(); // the notification shade or a dialog can bring the bars back
    }

    // ---- links from outside -------------------------------------------------------------------------

    private void handle(Intent intent) {
        if (intent == null) return;
        // the task's intent is not kept: a pairing secret in it would come back every time Android rebuilt the activity
        setIntent(new Intent(this, MainActivity.class));
        if ((intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return;
        try {
            String action = intent.getAction();
            if (Notify.ACTION_OPEN.equals(action)) {
                String fragment = Link.ticket(intent.getStringExtra(Notify.EXTRA_FRAGMENT));
                if (relay != null && fragment != null) showWeb(relay + "/#" + fragment);
            } else if (Intent.ACTION_VIEW.equals(action) && intent.getData() != null) {
                offer(intent.getDataString(), intent.getStringExtra("pair"), false);
            }
        } catch (RuntimeException e) {
            // an intent made not to be read: ignored
        }
    }

    /**
     * A link arrived, from another app or typed into the first screen. Nothing in it is believed: it is
     * parsed strictly, and a pairing only goes ahead after the person confirms the relay's name.
     */
    private void offer(String text, String extra, boolean typed) {
        Link link;
        try {
            link = Link.parse(text, extra);
        } catch (Link.Bad e) {
            say(e.getMessage(), typed);
            return;
        }
        if (!link.pairs()) {
            if (link.origin.equals(relay)) {
                if (link.fragment != null) showWeb(link.url());
            } else if (relay == null) {
                say(getString(R.string.pair_needs_code), typed);
            }
            return;
        }
        int what = Link.decide(relay, link);
        if (what == Link.PAIR_OTHER) {
            say(getString(R.string.pair_other_relay, relay.substring("https://".length())), typed);
            return;
        }
        if (dialog != null) dialog.dismiss();
        dialog = new AlertDialog.Builder(this)
            .setTitle(R.string.pair_ask)
            // the whole name, in the body: a title is cut with an ellipsis, and the end of a name is what tells whose it is
            .setMessage(getString(what == Link.PAIR_AGAIN ? R.string.pair_ask_again : R.string.pair_ask_text, link.host))
            .setNegativeButton(R.string.cancel, null)
            .setPositiveButton(R.string.pair, (d, which) -> pair(link))
            .show();
    }

    private void pair(Link link) {
        if (Link.decide(relay, link) == Link.PAIR_OTHER) return; // the relay changed while the question was on screen
        store.setWipe(false);
        store.setRelay(link.origin);
        relay = link.origin;
        destroyWeb(); // a fresh view: the client reads `#pair=` when it starts
        showWeb(link.url());
    }

    private void say(String text, boolean typed) {
        if (typed && pairError != null) {
            pairError.setText(text);
            pairError.setVisibility(View.VISIBLE);
            return;
        }
        if (dialog != null) dialog.dismiss();
        dialog = new AlertDialog.Builder(this).setMessage(text).setPositiveButton(R.string.ok, null).show();
    }

    // ---- the first screen ---------------------------------------------------------------------------

    private int dp(float value) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }

    /** The brand's fonts travel in the APK; if one cannot be read, the system's. */
    private Typeface font(String name, Typeface otherwise) {
        try {
            return Typeface.createFromAsset(getAssets(), "fonts/" + name + ".ttf");
        } catch (RuntimeException e) {
            return otherwise;
        }
    }

    private void showPair() {
        destroyWeb();
        if (webHolder != null) {
            root.removeView(webHolder);
            webHolder = null;
        }
        if (pairScreen != null) return;
        Typeface display = font("SpaceGrotesk-Medium", Typeface.create("sans-serif-medium", Typeface.NORMAL));
        Typeface body = font("Inter-Regular", Typeface.SANS_SERIF);
        Typeface strong = font("Inter-Medium", Typeface.create("sans-serif-medium", Typeface.NORMAL));

        LinearLayout column = new LinearLayout(this) {
            @Override
            protected void onMeasure(int width, int height) {
                int most = dp(440);
                if (MeasureSpec.getSize(width) > most) width = MeasureSpec.makeMeasureSpec(most, MeasureSpec.getMode(width));
                super.onMeasure(width, height);
            }
        };
        column.setOrientation(LinearLayout.VERTICAL);
        column.setGravity(Gravity.CENTER_HORIZONTAL);
        column.setPadding(dp(28), dp(24), dp(28), dp(24));

        // the official lockup, as the brand gives it (marca/png/orq-logo-light-1200.png): the nova and "orq"
        ImageView logo = new ImageView(this);
        logo.setImageResource(R.drawable.orq_logo);
        logo.setAdjustViewBounds(true);
        logo.setContentDescription(getString(R.string.app));
        column.addView(logo, new LinearLayout.LayoutParams(dp(208), ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = text(getString(R.string.pair_title), display, 26, TEXT);
        title.setLetterSpacing(-0.02f);
        title.setGravity(Gravity.CENTER);
        column.addView(title, spaced(32));

        String command = "orq rc pair";
        String how = getString(R.string.pair_how, command);
        SpannableString steps = new SpannableString(how);
        int at = how.indexOf(command);
        if (at >= 0) {
            steps.setSpan(new TypefaceSpan("monospace"), at, at + command.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            steps.setSpan(new ForegroundColorSpan(ICE), at, at + command.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        TextView explain = text(steps, body, 16, MUTED);
        explain.setGravity(Gravity.CENTER);
        explain.setLineSpacing(dp(4), 1f);
        column.addView(explain, spaced(12));

        TextView label = text(getString(R.string.pair_paste).toUpperCase(new Locale("es")), display, 11, ACCENT);
        label.setLetterSpacing(0.16f);
        LinearLayout.LayoutParams labelAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        labelAt.topMargin = dp(36);
        column.addView(label, labelAt);

        pairField = new EditText(this);
        pairField.setTypeface(body);
        pairField.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        pairField.setTextColor(TEXT);
        pairField.setHintTextColor(MUTED);
        pairField.setHint("https://…/#pair=…");
        pairField.setSingleLine(true);
        // a secret goes in here: the keyboard is asked not to learn it, and autofill not to keep it
        pairField.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        pairField.setImeOptions(EditorInfo.IME_ACTION_GO | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        pairField.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        pairField.setBackground(box(SURFACE, LINE));
        pairField.setPadding(dp(14), dp(14), dp(14), dp(14));
        pairField.setOnEditorActionListener((view, action, event) -> {
            if (action != EditorInfo.IME_ACTION_GO) return false;
            submit();
            return true;
        });
        LinearLayout.LayoutParams fieldAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        fieldAt.topMargin = dp(8);
        column.addView(pairField, fieldAt);

        pairError = text("", body, 14, ERROR);
        pairError.setVisibility(View.GONE);
        LinearLayout.LayoutParams errorAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        errorAt.topMargin = dp(8);
        column.addView(pairError, errorAt);

        Button go = new Button(this);
        go.setText(R.string.pair);
        go.setAllCaps(false);
        go.setTypeface(strong);
        go.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        go.setTextColor(INK);
        go.setBackground(box(ACCENT, 0));
        go.setStateListAnimator(null);
        go.setMinHeight(dp(50));
        go.setOnClickListener(view -> submit());
        LinearLayout.LayoutParams goAt = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        goAt.topMargin = dp(14);
        column.addView(go, goAt);

        TextView foot = text(getString(R.string.pair_foot, versionName()), body, 12, MUTED);
        foot.setGravity(Gravity.CENTER);
        foot.setLineSpacing(dp(3), 1f);
        column.addView(foot, spaced(28));

        FrameLayout centered = new FrameLayout(this);
        centered.addView(column, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER));
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(INK);
        scroll.addView(centered, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        if (edgeToEdge) scroll.setOnApplyWindowInsetsListener(MainActivity::paddedInsets);
        pairScreen = scroll;
        root.addView(scroll, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        scroll.requestApplyInsets();
    }

    private void hidePair() {
        if (pairScreen != null) root.removeView(pairScreen);
        pairScreen = null;
        pairField = null;
        pairError = null;
    }

    private void submit() {
        if (pairField == null) return;
        if (pairError != null) pairError.setVisibility(View.GONE);
        offer(pairField.getText().toString(), null, true);
    }

    private TextView text(CharSequence content, Typeface face, int sp, int color) {
        TextView view = new TextView(this);
        view.setText(content);
        view.setTypeface(face);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        view.setTextColor(color);
        return view;
    }

    private LinearLayout.LayoutParams spaced(int top) {
        LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        at.topMargin = dp(top);
        return at;
    }

    private GradientDrawable box(int fill, int stroke) {
        GradientDrawable box = new GradientDrawable();
        box.setColor(fill);
        box.setCornerRadius(dp(12));
        if (stroke != 0) box.setStroke(dp(1), stroke);
        return box;
    }

    // ---- the web view -------------------------------------------------------------------------------

    private void showWeb(String url) {
        hidePair();
        if (webHolder == null) {
            webHolder = new FrameLayout(this);
            webHolder.setBackgroundColor(INK);
            if (edgeToEdge) webHolder.setOnApplyWindowInsetsListener(this::holderInsets);
            root.addView(webHolder, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        }
        if (web == null) {
            try {
                createWeb();
            } catch (RuntimeException e) {
                // the phone has no working WebView (disabled, or in the middle of its own update)
                web = null;
                say(getString(R.string.no_webview), false);
                return;
            }
        }
        pageUrl = url; // what is loaded is always the paired relay: the bridge may answer from the first script on
        web.loadUrl(url);
    }

    @SuppressWarnings("SetJavaScriptEnabled")
    private void createWeb() {
        webViewStarted = true;
        WebView.setWebContentsDebuggingEnabled(debuggable);

        // a service worker's requests do not go through the view's client: the same rules, given here
        ServiceWorkerController workers = ServiceWorkerController.getInstance();
        ServiceWorkerWebSettings workerSettings = workers.getServiceWorkerWebSettings();
        workerSettings.setAllowContentAccess(false);
        workerSettings.setAllowFileAccess(false);
        workers.setServiceWorkerClient(new ServiceWorkerClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebResourceRequest request) {
                return intercept(request, false);
            }
        });

        WebView view = new WebView(this);
        view.setBackgroundColor(INK);
        view.setOverScrollMode(View.OVER_SCROLL_NEVER);
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setSafeBrowsingEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setGeolocationEnabled(false);
        settings.setSupportMultipleWindows(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportZoom(false);
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(view, false);

        view.setWebViewClient(new Pages());
        view.setWebChromeClient(new Chrome());
        view.setDownloadListener((url, agent, disposition, type, length) -> {
            // the view downloads nothing by itself; a file of the relay's (the app's update) is the browser's job
            Uri uri = Uri.parse(url);
            if ("https".equalsIgnoreCase(uri.getScheme())) openOutside(uri);
        });
        view.addJavascriptInterface(bridge, Native.OBJECT);

        web = view;
        webHolder.addView(view, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        webHolder.requestApplyInsets();
    }

    private void destroyWeb() {
        fullScreen.leave(); // the video's view is of the web view that is going
        if (microphoneRequest != null) {
            microphoneRequest.deny();
            microphoneRequest = null;
        }
        WebView view = web;
        web = null;
        pageUrl = null;
        if (view == null) return;
        if (webHolder != null) webHolder.removeView(view);
        view.stopLoading();
        view.removeJavascriptInterface(Native.OBJECT);
        view.setWebChromeClient(null);
        view.destroy();
    }

    /**
     * Every request of the view, on one of its own threads. Only the paired relay's origin exists for
     * it; what of it is a bundled file is answered from the APK; what is not is the relay's API, never
     * a page.
     */
    private WebResourceResponse intercept(WebResourceRequest request, boolean mainFrame) {
        Uri uri = request.getUrl();
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (!scheme.equals("https") && !scheme.equals("http")) return null; // blob: and data:, the page's own
        if (!Link.sameOrigin(uri.toString(), relay)) return refuse(403, "Forbidden");

        String accept = null;
        Map<String, String> asked = request.getRequestHeaders();
        if (asked != null) {
            for (Map.Entry<String, String> header : asked.entrySet()) {
                if ("accept".equalsIgnoreCase(header.getKey())) accept = header.getValue();
            }
        }
        String path = uri.getEncodedPath();
        boolean document = mainFrame || WebAssets.acceptsDocument(accept);
        WebAssets.Route route = WebAssets.route(request.getMethod(), path == null || path.isEmpty() ? "/" : path, document);
        if (route.asset != null) {
            try {
                InputStream file = getAssets().open(WebAssets.ROOT + "/" + route.asset, AssetManager.ACCESS_STREAMING);
                String[] type = WebAssets.type(route.asset);
                return new WebResourceResponse(type[0], type[1], 200, "OK", new HashMap<>(WebAssets.headers()), file);
            } catch (IOException e) {
                // not a file of the client
            }
        }
        switch (route.otherwise) {
            case WebAssets.NETWORK: return null;
            case WebAssets.NOT_FOUND: return refuse(404, "Not Found");
            case WebAssets.NOT_ALLOWED: return refuse(405, "Method Not Allowed");
            default: return refuse(403, "Forbidden");
        }
    }

    private static WebResourceResponse refuse(int status, String reason) {
        return new WebResourceResponse("text/plain", "utf-8", status, reason, new HashMap<>(WebAssets.headers()), new ByteArrayInputStream(new byte[0]));
    }

    private final class Pages extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            return intercept(request, request.isForMainFrame());
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (Link.sameOrigin(uri.toString(), relay)) {
                if (request.isForMainFrame() && WebAssets.isNetworkPath(uri.getEncodedPath())) {
                    // something the relay serves (the app's update): a download for the browser, never a page of this view
                    if (request.hasGesture()) openOutside(uri);
                    return true;
                }
                return false;
            }
            // anywhere else is not for this view: a link the person tapped opens in the browser, the rest is dropped
            if (request.isForMainFrame() && request.hasGesture() && "https".equalsIgnoreCase(uri.getScheme())) openOutside(uri);
            return true;
        }

        @Override
        public void onPageStarted(WebView view, String url, Bitmap icon) {
            if (view == web) pageUrl = url;
        }

        @Override
        public void doUpdateVisitedHistory(WebView view, String url, boolean reload) {
            if (view == web) pageUrl = url;
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (view == web) pageUrl = url;
        }

        @Override
        public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
            handler.cancel(); // a certificate that does not check out is never accepted
        }

        @Override
        public void onReceivedHttpAuthRequest(WebView view, HttpAuthHandler handler, String host, String realm) {
            handler.cancel();
        }

        @Override
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            // the process that draws the page died (Android took its memory, or it crashed): that view is dead
            if (view != web) return true;
            destroyWeb();
            if (isFinishing() || isDestroyed() || relay == null) return true;
            long now = SystemClock.elapsedRealtime();
            long[] recent = new long[crashes.length + 1];
            int n = 0;
            for (long when : crashes) if (now - when < 60_000) recent[n++] = when;
            recent[n++] = now;
            crashes = java.util.Arrays.copyOf(recent, n);
            if (n <= 3) {
                showWeb(relay + "/");
            } else {
                // dying over and over: stop, and let the person decide when to try again
                crashes = new long[0];
                if (dialog != null) dialog.dismiss();
                dialog = new AlertDialog.Builder(MainActivity.this)
                    .setMessage(R.string.view_crashed)
                    .setCancelable(false)
                    .setPositiveButton(R.string.retry, (d, which) -> { if (relay != null) showWeb(relay + "/"); })
                    .show();
            }
            return true;
        }
    }

    private final class Chrome extends WebChromeClient {
        /** The page may record audio (the voice note), and only the paired relay's page. Nothing else is granted. */
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            String[] wanted = request.getResources();
            boolean microphoneOnly = wanted != null && wanted.length == 1 && PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(wanted[0]);
            Uri origin = request.getOrigin();
            if (!microphoneOnly || origin == null || !Link.sameOrigin(origin.toString(), relay)) {
                request.deny();
                return;
            }
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                request.grant(new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                return;
            }
            if (microphoneRequest != null) microphoneRequest.deny();
            microphoneRequest = request;
            requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, ASK_MICROPHONE);
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest request) {
            if (microphoneRequest == request) microphoneRequest = null;
        }

        /** Without these two, the video player's full screen button does nothing. */
        @Override
        public void onShowCustomView(View view, CustomViewCallback callback) {
            fullScreen.enter(view, callback::onCustomViewHidden);
        }

        @Override
        public void onHideCustomView() {
            fullScreen.leave();
        }

        @Override
        public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) {
            callback.invoke(origin, false, false);
        }

        @Override
        public boolean onConsoleMessage(ConsoleMessage message) {
            return !debuggable; // what the page logs may be about the person's project: not into the phone's log
        }
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] permissions, int[] results) {
        boolean granted = results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED;
        if (request == ASK_MICROPHONE) {
            PermissionRequest waiting = microphoneRequest;
            microphoneRequest = null;
            if (waiting == null) return;
            if (granted) waiting.grant(new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            else waiting.deny();
        } else if (request == Dictation.ASK) {
            dictation.permitted(granted);
        } else if (request == ASK_NOTICES) {
            if (granted) {
                notices(true);
            } else {
                // answered at once means Android did not even ask (it was denied before): the switch is in its settings
                if (SystemClock.elapsedRealtime() - noticesAsked < 400) openNotificationSettings();
                noticesSettled(getString(R.string.notices_denied));
            }
        }
    }

    // ---- what the bridge asks of the activity (main thread unless said) ------------------------------

    /** Any thread: whether the view is showing the paired relay, the only page the bridge answers to. */
    boolean trusted() {
        return Link.sameOrigin(pageUrl, relay);
    }

    /** Any thread. */
    String relay() {
        return relay;
    }

    /** Any thread: hands the page the answer to a request, as an `orq-native` event. */
    void emit(Map<String, Object> detail) {
        String script = Native.script(detail);
        runOnUiThread(() -> {
            WebView view = web;
            if (view != null && trusted()) view.evaluateJavascript(script, null);
        });
    }

    long versionCode() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).getLongVersionCode();
        } catch (PackageManager.NameNotFoundException e) {
            return 0;
        }
    }

    String versionName() {
        try {
            String name = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            return name == null ? "" : name;
        } catch (PackageManager.NameNotFoundException e) {
            return "";
        }
    }

    /**
     * No screenshots, screen recordings or picture in the list of recent apps, unless the person turned
     * «Permitir capturas» on (to send a picture of an error). A debug build always allows them, to test.
     */
    private void applyCapture() {
        Window window = getWindow();
        if (debuggable || store.capture()) window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
        else window.addFlags(WindowManager.LayoutParams.FLAG_SECURE);
    }

    boolean captureOn() {
        return debuggable || store.capture();
    }

    void capture(boolean on) {
        store.setCapture(on);
        applyCapture();
    }

    boolean noticesOn() {
        return NoticeService.wanted(this, store);
    }

    void notices(boolean on) {
        if (!on) {
            store.setNotices(false);
            NoticeService.sync(this);
            noticesSettled(null);
            return;
        }
        if (relay == null || !store.hasCredentials()) {
            noticesSettled(getString(R.string.notices_need_pairing));
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            noticesAsked = SystemClock.elapsedRealtime();
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, ASK_NOTICES);
            return; // the answer comes in onRequestPermissionsResult
        }
        if (!Notify.enabled(this)) {
            openNotificationSettings();
            noticesSettled(getString(R.string.notices_denied));
            return;
        }
        store.setNotices(true);
        NoticeService.sync(this);
        noticesSettled(null);
    }

    private void noticesSettled(String error) {
        Map<String, Object> detail = error == null ? Native.ok("notices") : Native.fail("notices", "denied", error);
        detail.put("on", noticesOn());
        emit(detail);
    }

    private void openNotificationSettings() {
        try {
            startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
        } catch (RuntimeException e) {
            // a phone without that screen
        }
    }

    /** The client kept a (new) pairing: if the service is listening, it starts over with it. */
    void credentialsChanged() {
        if (store.notices()) NoticeService.restart(this);
    }

    /** «Olvidar». */
    void forget() {
        store.forget();
        applyCapture(); // forgetting turns the screenshots off again
        door.forget();
        saver.abandonAll();
        relay = null;
        NoticeService.sync(this);
        Notify.clear(this);
        if (web != null) {
            web.clearCache(true);
            web.clearHistory();
            web.clearFormData();
            web.clearSslPreferences();
        }
        showPair(); // the view is destroyed first: a page that is gone cannot write again what is cleared next
        CookieManager cookies = CookieManager.getInstance();
        cookies.removeAllCookies(null);
        cookies.flush();
        WebStorage.getInstance().deleteAllData(); // IndexedDB (the client's keys), localStorage, Web SQL
    }

    /**
     * Opens an `https` link in the phone's browser. A link to the paired relay would come straight
     * back (this app is who opens that host's links), so then a browser is named explicitly.
     */
    @SuppressWarnings("deprecation")
    void openOutside(Uri uri) {
        if (!"https".equalsIgnoreCase(uri.getScheme())) return;
        Intent view = new Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            PackageManager packages = getPackageManager();
            ResolveInfo first = packages.resolveActivity(view, PackageManager.MATCH_DEFAULT_ONLY);
            if (first != null && first.activityInfo != null && getPackageName().equals(first.activityInfo.packageName)) {
                Intent anyPage = new Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com/")).addCategory(Intent.CATEGORY_BROWSABLE);
                for (ResolveInfo browser : packages.queryIntentActivities(anyPage, PackageManager.MATCH_DEFAULT_ONLY)) {
                    if (browser.activityInfo != null && !getPackageName().equals(browser.activityInfo.packageName)) {
                        view.setPackage(browser.activityInfo.packageName);
                        break;
                    }
                }
                if (view.getPackage() == null) throw new android.content.ActivityNotFoundException();
            }
            startActivity(view);
        } catch (RuntimeException e) {
            Toast.makeText(this, R.string.no_browser, Toast.LENGTH_LONG).show();
        }
    }
}
