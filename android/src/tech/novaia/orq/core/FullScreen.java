package tech.novaia.orq.core;

/**
 * The cycle of something the page shows over the whole screen (the video player's own button): in
 * once, and out once, whoever asks first. It is the player, the system's back button or the activity
 * going away, and the web view usually answers one of those with a second «hide»: only the first
 * counts. The view and the window are the {@link Screen}'s business, so that the cycle is tested with
 * the JDK alone.
 */
public final class FullScreen {
    public interface Screen {
        /** Puts the view over everything, takes the system bars away and lets the phone turn. */
        void show(Object view);

        /** Takes the view away, and puts the bars and the orientation back as {@link #show} found them. */
        void hide(Object view);
    }

    private final Screen screen;
    private Object view;
    private Runnable over;

    public FullScreen(Screen screen) {
        this.screen = screen;
    }

    public boolean on() {
        return view != null;
    }

    /** @param over tells whoever gave the view that it is not on screen any more */
    public void enter(Object view, Runnable over) {
        if (this.view != null) {
            over.run(); // one at a time: a second view is turned away, and the first one stays
            return;
        }
        this.view = view;
        this.over = over;
        screen.show(view);
    }

    /** @return whether there was something to leave */
    public boolean leave() {
        Object leaving = view;
        if (leaving == null) return false;
        Runnable tell = over;
        view = null; // first: telling may bring another «leave» before it returns
        over = null;
        screen.hide(leaving);
        tell.run();
        return true;
    }
}
