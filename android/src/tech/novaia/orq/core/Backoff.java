package tech.novaia.orq.core;

/**
 * How long the notice service waits before asking the relay again after something went wrong:
 * 2 s, 4 s, 8 s… up to 5 minutes, each a little shorter or longer so that several phones of a house
 * do not all come back at once. A good answer starts over.
 */
public final class Backoff {
    public static final long FIRST_MS = 2_000;
    public static final long MAX_MS = 5 * 60_000;

    private long next = FIRST_MS;

    public void reset() {
        next = FIRST_MS;
    }

    /** @param chance a number in [0, 1), from a random source */
    public long next(double chance) {
        long base = next;
        next = Math.min(MAX_MS, next * 2);
        long wait = (long) (base * (0.8 + 0.4 * chance));
        return Math.max(FIRST_MS, Math.min(MAX_MS, wait));
    }

    /**
     * What a `429` asks for in `Retry-After` (seconds), kept between the first wait and the longest;
     * the usual growing wait when the header is missing or is not a number.
     */
    public long retryAfter(String header, double chance) {
        long usual = next(chance);
        if (header == null) return usual;
        try {
            long seconds = Long.parseLong(header.trim());
            if (seconds < 0 || seconds > 86_400) return usual;
            return Math.max(FIRST_MS, Math.min(MAX_MS, seconds * 1000));
        } catch (NumberFormatException e) {
            return usual;
        }
    }

    /**
     * The relay is asked to hold the answer up to 50 s. One that comes back empty at once (a relay
     * that does not wait, or something in between that answers for it) must not become a busy loop.
     */
    public static boolean tooFast(long elapsedMs, int notices) {
        return notices == 0 && elapsedMs < 1_000;
    }
}
