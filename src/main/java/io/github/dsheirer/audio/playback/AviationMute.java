/*
 * *****************************************************************************
 * Copyright (C) 2014-2026 Dennis Sheirer
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>
 * ****************************************************************************
 */

package io.github.dsheirer.audio.playback;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.github.dsheirer.alias.Alias;
import io.github.dsheirer.alias.AliasList;
import io.github.dsheirer.audio.AudioSegment;
import io.github.dsheirer.identifier.Identifier;
import io.github.dsheirer.identifier.talkgroup.TalkgroupIdentifier;
import io.github.dsheirer.settings.paging.PagingSettings;
import java.net.ConnectException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Aviation mute: while it is on, calls on the airport and helicopter talkgroups are not played on this PC.  They
 * are still recorded and sent to the transcriber, so they are still transcribed and shown on the aviation page.
 *
 * The switch lives in the transcriber (the Listen page's "Mute aviation" button, and View > Mute Aviation Audio
 * here), so the Listen page, the PC speakers player and this window always agree.  This asks the transcriber every
 * few seconds: GET /listen/aviation-mute answers {"muted": true|false, "talkgroups": ["9101", ...]}.  The talkgroups
 * leave out 121.5, which is never muted.  When the transcriber can't be reached, the last answer is kept.
 *
 * A click on the switch that the transcriber doesn't take is told to the user: set() completes with plain words for
 * the window to show, and the menu text (menuText()) says the transcriber is not running while it can't be reached.
 * A failed "mute" changes nothing.  A failed "play again" plays aviation on this PC anyway, so the user is never
 * stuck with muted audio while the transcriber is down; when the transcriber answers again, its switch wins, as
 * always.  Nothing here shows anything itself, so a run with no window is not affected.
 */
public class AviationMute
{
    private static final Logger mLog = LoggerFactory.getLogger(AviationMute.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final HttpClient HTTP_CLIENT = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
    private static final long POLL_SECONDS = 3;
    private static final long FAILURE_LOG_INTERVAL_MS = 10 * 60 * 1000;

    /**
     * Name of the View menu item.
     */
    public static final String MENU_TEXT = "Mute Aviation Audio";

    /**
     * What the last ask or click found at the transcriber.
     */
    public enum Reach
    {
        /** It answered (also the state before the first ask). */
        OK(""),
        /** Nothing is listening at its address: it is not running. */
        NOT_RUNNING(" (transcriber not running)"),
        /** It didn't answer in time, or the connection broke. */
        NOT_ANSWERING(" (transcriber not answering)"),
        /** It answered 503: it is running but still starting up. */
        STARTING(" (transcriber still starting)"),
        /** It answered with an error (404: an older transcriber, or its Listen page is turned off). */
        ERROR(" (transcriber answered with an error)");

        private final String mMenuSuffix;

        Reach(String menuSuffix)
        {
            mMenuSuffix = menuSuffix;
        }
    }

    /**
     * What came of a click on the switch.
     * @param wantMuted what the user asked for
     * @param ok true when the transcriber took the click
     * @param problem plain words for why it didn't (null when ok)
     */
    public record SwitchResult(boolean wantMuted, boolean ok, String problem)
    {
        /**
         * What to tell the user, in plain words, or null when the switch worked.
         */
        public String message()
        {
            if(ok)
            {
                return null;
            }

            if(wantMuted)
            {
                return "Aviation audio was not muted: " + problem + ".\n\nThe mute switch is kept by the " +
                    "transcriber, so that the Listen page, phones and this PC agree. Try again once the transcriber " +
                    "is running.";
            }

            return "Aviation audio plays on this PC again, but the transcriber could not be told: " + problem +
                ".\n\nWhen the transcriber answers again, its Mute aviation switch takes over: if the switch is " +
                "still on there, aviation audio is muted again.";
        }
    }

    private static volatile Set<String> sMutedTalkgroups = Collections.emptySet();
    private static volatile boolean sMuted = false;
    private static volatile Reach sReach = Reach.OK;
    // Guarded by AviationMute.class. Only accept a poll if it overlapped no local switch operation.
    private static long sClickRevision;
    private static int sPendingClicks;
    private static volatile long sLastFailureLog = 0;
    private static volatile ScheduledExecutorService sExecutor;
    private static final List<Runnable> sListeners = new CopyOnWriteArrayList<>();

    private AviationMute()
    {
    }

    /**
     * Transcriber address of the switch, next to the one two-tone pages go to.
     */
    public static String muteUrl(String pageUrl)
    {
        String url = pageUrl == null || pageUrl.isBlank() ? PagingSettings.DEFAULT_TRANSCRIBER_URL : pageUrl.strip();

        if(url.endsWith("/api/page"))
        {
            url = url.substring(0, url.length() - "/api/page".length());
        }

        while(url.endsWith("/"))
        {
            url = url.substring(0, url.length() - 1);
        }

        return url + "/listen/aviation-mute";
    }

    /**
     * Starts asking the transcriber in the background.  Calling it again does nothing.
     * @param pageUrl supplies the transcriber's two-tone page address (Preferences > Paging), read on every ask
     */
    public static synchronized void start(Supplier<String> pageUrl)
    {
        if(sExecutor != null)
        {
            return;
        }

        sExecutor = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread thread = new Thread(r, "sdrtrunk aviation mute");
            thread.setDaemon(true);
            return thread;
        });
        sExecutor.scheduleWithFixedDelay(() -> {
            try
            {
                refresh(muteUrl(pageUrl.get()));
            }
            catch(Throwable t)
            {
                logFailure(t.getMessage());
            }
        }, 1, POLL_SECONDS, TimeUnit.SECONDS);
    }

    /**
     * Called (on a background thread) whenever the switch, or whether the transcriber can be reached, changes, and
     * after every click's answer.
     */
    public static void addListener(Runnable listener)
    {
        sListeners.add(listener);
    }

    /**
     * Removes a listener added with addListener.
     */
    public static void removeListener(Runnable listener)
    {
        sListeners.remove(listener);
    }

    /**
     * What the last ask or click found at the transcriber.
     */
    public static Reach getReach()
    {
        return sReach;
    }

    /**
     * Text for the View menu item: says so while the transcriber can't be reached.
     */
    public static String menuText()
    {
        return MENU_TEXT + sReach.mMenuSuffix;
    }

    /**
     * Whether aviation audio is muted now.
     */
    public static boolean isMuted()
    {
        return sMuted;
    }

    /**
     * Whether this call is on a muted aviation talkgroup, by talkgroup number or alias name.
     */
    public static boolean isMuted(AudioSegment audioSegment)
    {
        Set<String> muted = sMutedTalkgroups;

        if(muted.isEmpty() || audioSegment == null)
        {
            return false;
        }

        Identifier identifier = audioSegment.getIdentifierCollection().getToIdentifier();

        if(identifier == null)
        {
            return false;
        }

        if(identifier instanceof TalkgroupIdentifier talkgroup &&
            muted.contains(String.valueOf(talkgroup.getValue())))
        {
            return true;
        }

        AliasList aliasList = audioSegment.getAliasList();

        if(aliasList != null)
        {
            for(Alias alias: aliasList.getAliases(identifier))
            {
                if(alias.getName() != null && muted.contains(alias.getName().strip().toLowerCase(Locale.ROOT)))
                {
                    return true;
                }
            }
        }

        return false;
    }

    /**
     * Reads the transcriber's answer and applies it.
     * @param json body
     * @return true when the body could be read
     */
    public static boolean apply(String json)
    {
        boolean changed;

        synchronized(AviationMute.class)
        {
            try
            {
                JsonNode root = MAPPER.readTree(json);

                if(root == null || !root.has("muted"))
                {
                    return false;
                }

                boolean muted = root.path("muted").asBoolean(false);
                Set<String> talkgroups = new HashSet<>();

                if(muted)
                {
                    for(JsonNode item: root.path("talkgroups"))
                    {
                        String value = item.asText("").strip().toLowerCase(Locale.ROOT);

                        if(!value.isEmpty())
                        {
                            talkgroups.add(value);
                        }
                    }
                }

                changed = muted != sMuted;
                sMutedTalkgroups = Collections.unmodifiableSet(talkgroups);
                sMuted = muted;

                if(changed)
                {
                    mLog.info("Aviation audio " + (muted ? "muted (still recorded and transcribed): talkgroups " +
                        talkgroups : "playing again"));
                }
            }
            catch(Exception e)
            {
                return false;
            }
        }

        if(changed)
        {
            notifyListeners();
        }

        return true;
    }

    /**
     * Asks the transcriber once (the background poll).  Logs at most one line every 10 minutes while it can't.
     */
    static void refresh(String url)
    {
        long revision;
        synchronized(AviationMute.class)
        {
            if(sPendingClicks != 0)
            {
                return;
            }
            revision = sClickRevision;
        }

        try
        {
            HttpRequest request = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(4)).GET().build();
            HttpResponse<String> response = HTTP_CLIENT.send(request, HttpResponse.BodyHandlers.ofString());

            synchronized(AviationMute.class)
            {
                if(revision != sClickRevision)
                {
                    return;
                }

                if(response.statusCode() / 100 != 2 || !apply(response.body()))
                {
                    //An older transcriber, or one with [listen] turned off, answers 404; one starting up answers 503.
                    //The last answer is kept (none = not muted)
                    setReach(reachOf(response.statusCode()));
                    logFailure("transcriber at " + url + " answered " + response.statusCode());
                }
                else
                {
                    setReach(Reach.OK);
                }
            }
        }
        catch(InterruptedException ie)
        {
            Thread.currentThread().interrupt();
        }
        catch(Exception e)
        {
            synchronized(AviationMute.class)
            {
                if(revision == sClickRevision)
                {
                    setReach(reachOf(e));
                    logFailure("couldn't reach the transcriber at " + url + " - " + e.getMessage());
                }
            }
        }
    }

    /**
     * Turns the mute on or off at the transcriber (View menu), in the background.  Shows nothing itself: the window
     * shows the result's message.
     * @param pageUrl the transcriber's two-tone page address (Preferences > Paging)
     * @return completes (never exceptionally) once the transcriber answered or couldn't be reached, after the
     * listeners were told
     */
    public static CompletableFuture<SwitchResult> set(String pageUrl, boolean muted)
    {
        synchronized(AviationMute.class)
        {
            sClickRevision++;
            sPendingClicks++;
        }

        // Return a copy so cancelling the caller's future cannot prevent polling from resuming.
        return sendClick(pageUrl, muted).whenComplete((result, error) -> {
            synchronized(AviationMute.class)
            {
                sPendingClicks--;
            }
        }).copy();
    }

    private static CompletableFuture<SwitchResult> sendClick(String pageUrl, boolean muted)
    {
        String url = muteUrl(pageUrl);
        HttpRequest request;

        try
        {
            request = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(4))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString("{\"muted\": " + muted + "}")).build();
        }
        catch(Exception e)
        {
            return CompletableFuture.completedFuture(failed(muted, Reach.NOT_ANSWERING,
                "bad transcriber address " + url, "the transcriber address (Settings > Two-Tone Paging) is not " +
                    "a valid web address"));
        }

        try
        {
            return HTTP_CLIENT.sendAsync(request, HttpResponse.BodyHandlers.ofString()).handle((response, error) -> {
                if(error != null)
                {
                    Reach reach = reachOf(error);
                    return failed(muted, reach, "couldn't reach the transcriber at " + url + " - " +
                        error.getMessage(), reach == Reach.NOT_RUNNING ? "the transcriber is not running" :
                        "the transcriber did not answer in time (it may be busy or still starting)");
                }

                if(response.statusCode() / 100 != 2)
                {
                    return failed(muted, reachOf(response.statusCode()), "the transcriber at " + url + " answered " +
                        response.statusCode(), problemOf(response.statusCode()));
                }

                if(!apply(response.body()))
                {
                    return failed(muted, Reach.ERROR, "couldn't read the answer of the transcriber at " + url,
                        "the transcriber's answer could not be read");
                }

                //Its answer is the switch now, even if it isn't what was asked for
                sReach = Reach.OK;
                notifyListeners();
                return new SwitchResult(muted, true, null);
            });
        }
        catch(Exception e)
        {
            Reach reach = reachOf(e);
            return CompletableFuture.completedFuture(failed(muted, reach, "couldn't reach the transcriber at " +
                url + " - " + e.getMessage(), reach == Reach.NOT_RUNNING ? "the transcriber is not running" :
                "the transcriber could not be reached"));
        }
    }

    /**
     * Whether a failed ask means nothing is running at the address, or it didn't answer.
     */
    static Reach reachOf(Throwable error)
    {
        for(Throwable cause = error; cause != null; cause = cause.getCause())
        {
            if(cause instanceof HttpTimeoutException)
            {
                return Reach.NOT_ANSWERING;
            }

            if(cause instanceof ConnectException)
            {
                return Reach.NOT_RUNNING;
            }
        }

        return Reach.NOT_ANSWERING;
    }

    /**
     * What a non-2xx answer means: 503 is a transcriber still starting up, anything else an error.
     */
    static Reach reachOf(int statusCode)
    {
        return statusCode == 503 ? Reach.STARTING : Reach.ERROR;
    }

    /**
     * Plain words for a click the transcriber answered with a non-2xx status.
     */
    static String problemOf(int statusCode)
    {
        return switch(statusCode)
        {
            case 503 -> "the transcriber is still starting (wait a few seconds)";
            case 404 -> "the transcriber answered 404 (it may be an older version, or its Listen page is turned off)";
            default -> "the transcriber answered with an error (" + statusCode + ")";
        };
    }

    /**
     * A click the transcriber didn't take: logs it, plays aviation here when the user asked for that, and tells the
     * listeners so the menu shows the real state.
     */
    private static SwitchResult failed(boolean wantMuted, Reach reach, String logMessage, String problem)
    {
        mLog.warn("Aviation mute: " + logMessage);
        sReach = reach;

        if(!wantMuted)
        {
            playHere();
        }

        notifyListeners();
        return new SwitchResult(wantMuted, false, problem);
    }

    /**
     * Plays aviation audio on this PC until the transcriber answers again.
     */
    private static synchronized void playHere()
    {
        if(sMuted)
        {
            sMutedTalkgroups = Collections.emptySet();
            sMuted = false;
            mLog.info("Aviation audio playing again on this PC (the transcriber couldn't be told; its switch " +
                "takes over again when it answers)");
        }
    }

    private static void setReach(Reach reach)
    {
        if(sReach != reach)
        {
            sReach = reach;
            notifyListeners();
        }
    }

    /**
     * Test only: back to the state at start.
     */
    static void reset()
    {
        apply("{\"muted\": false, \"talkgroups\": []}");
        sReach = Reach.OK;
        sLastFailureLog = 0;
    }

    private static void notifyListeners()
    {
        for(Runnable listener: sListeners)
        {
            try
            {
                listener.run();
            }
            catch(Throwable t)
            {
                mLog.warn("Aviation mute: a listener failed", t);
            }
        }
    }

    private static void logFailure(String message)
    {
        long now = System.currentTimeMillis();

        if(now - sLastFailureLog > FAILURE_LOG_INTERVAL_MS)
        {
            sLastFailureLog = now;
            mLog.info("Aviation mute: " + message + " (until it answers, aviation audio stays " +
                (sMuted ? "muted" : "playing") + ")");
        }
    }
}
