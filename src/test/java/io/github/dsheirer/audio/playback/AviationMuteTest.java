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

import com.sun.net.httpserver.HttpServer;
import io.github.dsheirer.alias.AliasList;
import io.github.dsheirer.audio.AudioSegment;
import io.github.dsheirer.module.decode.am.AMTalkgroup;
import java.io.IOException;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.http.HttpConnectTimeoutException;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Aviation mute: reading the transcriber's switch, matching calls to it, and telling the user when a click on the
 * switch doesn't reach the transcriber.  The transcriber is played by a small web server on 127.0.0.1 that each test
 * starts itself; no window is opened (the window only shows what these results say).
 */
public class AviationMuteTest
{
    private final AtomicInteger mListenerCalls = new AtomicInteger();
    private final Runnable mListener = mListenerCalls::incrementAndGet;
    private final List<HttpServer> mServers = new CopyOnWriteArrayList<>();

    @BeforeEach
    void listen()
    {
        AviationMute.reset();
        AviationMute.addListener(mListener);
    }

    @AfterEach
    void unmute()
    {
        AviationMute.removeListener(mListener);
        mServers.forEach(server -> server.stop(0));
        AviationMute.reset();
    }

    @Test
    void addressIsNextToThePageAddress()
    {
        assertEquals("http://localhost:3000/listen/aviation-mute", AviationMute.muteUrl("http://localhost:3000/api/page"));
        assertEquals("http://localhost:3000/listen/aviation-mute", AviationMute.muteUrl(null));
        assertEquals("http://pc:3000/listen/aviation-mute", AviationMute.muteUrl("http://pc:3000/"));
    }

    @Test
    void mutesOnlyTheListedTalkgroupsWhileOn()
    {
        AudioSegment tower = segment(9102);
        AudioSegment guard = segment(9103);
        AudioSegment fire = segment(9000);
        assertFalse(AviationMute.isMuted(tower));

        assertTrue(AviationMute.apply("{\"muted\": true, \"talkgroups\": [\"9101\", \"9102\", \"9104\"]}"));
        assertTrue(AviationMute.isMuted());
        assertTrue(AviationMute.isMuted(tower));
        assertFalse(AviationMute.isMuted(guard), "121.5 is never muted");
        assertFalse(AviationMute.isMuted(fire));

        assertTrue(AviationMute.apply("{\"muted\": false, \"talkgroups\": [\"9101\", \"9102\"]}"));
        assertFalse(AviationMute.isMuted());
        assertFalse(AviationMute.isMuted(tower));
    }

    @Test
    void aBadAnswerChangesNothing()
    {
        AviationMute.apply("{\"muted\": true, \"talkgroups\": [\"9102\"]}");
        assertFalse(AviationMute.apply("not json"));
        assertFalse(AviationMute.apply("{\"detail\": \"Not Found\"}"));
        assertTrue(AviationMute.isMuted(segment(9102)));
    }

    @Test
    void aMuteClickTheTranscriberTakesIsApplied() throws Exception
    {
        List<String> posted = new CopyOnWriteArrayList<>();
        String url = transcriber(200, "{\"muted\": true, \"talkgroups\": [\"9102\"]}", posted);

        AviationMute.SwitchResult result = AviationMute.set(url, true).get(20, TimeUnit.SECONDS);

        assertTrue(result.ok());
        assertNull(result.message(), "nothing to tell the user");
        assertTrue(AviationMute.isMuted());
        assertTrue(AviationMute.isMuted(segment(9102)));
        assertEquals("Mute Aviation Audio", AviationMute.menuText());
        assertEquals(List.of("{\"muted\": true}"), posted);
        assertTrue(mListenerCalls.get() >= 1, "the menu is told after every click");
    }

    @Test
    void theTranscribersAnswerWinsOverTheClick() throws Exception
    {
        String url = transcriber(200, "{\"muted\": false, \"talkgroups\": []}", null);

        AviationMute.SwitchResult result = AviationMute.set(url, true).get(20, TimeUnit.SECONDS);

        assertTrue(result.ok());
        assertFalse(AviationMute.isMuted(), "the menu never shows muted when the transcriber didn't take it");
        assertTrue(mListenerCalls.get() >= 1, "the menu is told even though nothing changed, to undo the click");
    }

    @Test
    void aMuteClickWithTheTranscriberNotRunningIsToldAndChangesNothing() throws Exception
    {
        String url = notRunning();

        AviationMute.SwitchResult result = AviationMute.set(url, true).get(20, TimeUnit.SECONDS);

        assertFalse(result.ok());
        assertTrue(result.message().startsWith("Aviation audio was not muted: the transcriber is not running."),
            result.message());
        assertFalse(AviationMute.isMuted(), "the menu shows not muted");
        assertEquals(AviationMute.Reach.NOT_RUNNING, AviationMute.getReach());
        assertEquals("Mute Aviation Audio (transcriber not running)", AviationMute.menuText());
        assertTrue(mListenerCalls.get() >= 1, "the menu is told, so its check mark goes back");
    }

    @Test
    void anUnmuteClickWithTheTranscriberNotRunningPlaysHereUntilItAnswers() throws Exception
    {
        AviationMute.apply("{\"muted\": true, \"talkgroups\": [\"9101\", \"9102\"]}");
        String down = notRunning();

        AviationMute.SwitchResult result = AviationMute.set(down, false).get(20, TimeUnit.SECONDS);

        assertFalse(result.ok());
        assertTrue(result.message().startsWith("Aviation audio plays on this PC again, but the transcriber could " +
            "not be told: the transcriber is not running."), result.message());
        assertFalse(AviationMute.isMuted(), "the user is not stuck with muted audio");
        assertFalse(AviationMute.isMuted(segment(9102)));

        //The poll keeps failing: still playing here
        AviationMute.refresh(AviationMute.muteUrl(down));
        assertFalse(AviationMute.isMuted());
        assertEquals("Mute Aviation Audio (transcriber not running)", AviationMute.menuText());

        //The transcriber is back, with its switch still on: its switch wins, as before
        String back = transcriber(200, "{\"muted\": true, \"talkgroups\": [\"9102\"]}", null);
        AviationMute.refresh(AviationMute.muteUrl(back));
        assertTrue(AviationMute.isMuted());
        assertTrue(AviationMute.isMuted(segment(9102)));
        assertEquals(AviationMute.Reach.OK, AviationMute.getReach());
        assertEquals("Mute Aviation Audio", AviationMute.menuText());
    }

    @Test
    void aClickTheTranscriberTurnsDownIsTold() throws Exception
    {
        String url = transcriber(404, "{\"detail\": \"Not Found\"}", null);

        AviationMute.SwitchResult result = AviationMute.set(url, true).get(20, TimeUnit.SECONDS);

        assertFalse(result.ok());
        assertTrue(result.message().contains("the transcriber answered 404"), result.message());
        assertFalse(AviationMute.isMuted());
        assertEquals("Mute Aviation Audio (transcriber answered with an error)", AviationMute.menuText());
    }

    @Test
    void aClickWhileTheTranscriberIsStartingSaysItIsStarting() throws Exception
    {
        String url = transcriber(503, "{\"detail\": \"Still starting up\"}", null);

        AviationMute.SwitchResult result = AviationMute.set(url, true).get(20, TimeUnit.SECONDS);

        assertFalse(result.ok());
        assertTrue(result.message().contains("the transcriber is still starting"), result.message());
        assertFalse(result.message().contains("older version"), result.message());
        assertFalse(AviationMute.isMuted());
        assertEquals(AviationMute.Reach.STARTING, AviationMute.getReach());
        assertEquals("Mute Aviation Audio (transcriber still starting)", AviationMute.menuText());
    }

    @Test
    void thePollSaysTheTranscriberIsStartingAndOtherErrorsAreErrors() throws Exception
    {
        AviationMute.refresh(AviationMute.muteUrl(transcriber(503, "{\"detail\": \"Still starting up\"}", null)));
        assertEquals("Mute Aviation Audio (transcriber still starting)", AviationMute.menuText());

        AviationMute.refresh(AviationMute.muteUrl(transcriber(500, "{\"detail\": \"boom\"}", null)));
        assertEquals("Mute Aviation Audio (transcriber answered with an error)", AviationMute.menuText());
        assertEquals("the transcriber answered with an error (500)", AviationMute.problemOf(500));
    }

    @Test
    void aBadAddressIsTold() throws Exception
    {
        AviationMute.SwitchResult result = AviationMute.set("not a web address", true).get(20, TimeUnit.SECONDS);

        assertFalse(result.ok());
        assertTrue(result.message().contains("not a valid web address"), result.message());
        assertFalse(AviationMute.isMuted());
    }

    @Test
    void aDelayedPollCannotUndoAClickOrChangeReach() throws Exception
    {
        String click = transcriber(200, "{\"muted\": true, \"talkgroups\": [9102]}", null);
        for(int status: new int[]{200, 503})
        {
            AviationMute.reset();
            CountDownLatch received = new CountDownLatch(1);
            CountDownLatch release = new CountDownLatch(1);
            String poll = AviationMute.muteUrl(transcriber(status, "{\"muted\": false}", null, () -> {
                received.countDown();
                try
                {
                    release.await(10, TimeUnit.SECONDS);
                }
                catch(InterruptedException e)
                {
                    Thread.currentThread().interrupt();
                }
            }));
            CompletableFuture<Void> pending = CompletableFuture.runAsync(() -> AviationMute.refresh(poll));
            try
            {
                assertTrue(received.await(10, TimeUnit.SECONDS));
                assertTrue(AviationMute.set(click, true).get(10, TimeUnit.SECONDS).ok());
            }
            finally
            {
                release.countDown();
            }
            pending.get(10, TimeUnit.SECONDS);
            assertTrue(AviationMute.isMuted(segment(9102)));
            assertEquals(AviationMute.Reach.OK, AviationMute.getReach());

            // A fresh poll after the click still observes changes from another device.
            AviationMute.refresh(poll);
            if(status == 200)
            {
                assertFalse(AviationMute.isMuted());
            }
            else
            {
                assertEquals(AviationMute.Reach.STARTING, AviationMute.getReach());
            }
        }
    }

    @Test
    void thePollTellsTheMenuOnlyWhenReachChanges() throws Exception
    {
        String down = AviationMute.muteUrl(notRunning());

        AviationMute.refresh(down);
        AviationMute.refresh(down);
        assertEquals(1, mListenerCalls.get(), "one change, one call");
        assertEquals("Mute Aviation Audio (transcriber not running)", AviationMute.menuText());

        AviationMute.refresh(AviationMute.muteUrl(transcriber(200, "{\"muted\": false, \"talkgroups\": []}",
            null)));
        assertEquals(2, mListenerCalls.get());
        assertEquals("Mute Aviation Audio", AviationMute.menuText());
    }

    @Test
    void notRunningAndNotAnsweringAreTold()
    {
        assertEquals(AviationMute.Reach.NOT_RUNNING,
            AviationMute.reachOf(new CompletionException(new ConnectException("Connection refused"))));
        assertEquals(AviationMute.Reach.NOT_ANSWERING,
            AviationMute.reachOf(new CompletionException(new HttpConnectTimeoutException("timed out"))));
        assertEquals(AviationMute.Reach.NOT_ANSWERING,
            AviationMute.reachOf(new HttpTimeoutException("request timed out")));
        assertEquals(AviationMute.Reach.NOT_ANSWERING, AviationMute.reachOf(new IOException("connection reset")));
    }

    /**
     * Starts a stand-in transcriber on 127.0.0.1 that answers every ask and click with the same status and body.
     * @param posted gets the body of each click, when not null
     * @return its two-tone page address, as set in SDRTrunk
     */
    private String transcriber(int status, String body, List<String> posted) throws IOException
    {
        return transcriber(status, body, posted, () -> {});
    }

    private String transcriber(int status, String body, List<String> posted, Runnable beforeReply) throws IOException
    {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/listen/aviation-mute", exchange -> {
            String request = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);

            if(posted != null && "POST".equals(exchange.getRequestMethod()))
            {
                posted.add(request);
            }

            beforeReply.run();
            byte[] answer = body.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, answer.length);

            try(OutputStream out = exchange.getResponseBody())
            {
                out.write(answer);
            }
        });
        server.start();
        mServers.add(server);
        return "http://127.0.0.1:" + server.getAddress().getPort() + "/api/page";
    }

    /**
     * An address on 127.0.0.1 where nothing listens.
     */
    private static String notRunning() throws IOException
    {
        int port;

        try(ServerSocket socket = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")))
        {
            port = socket.getLocalPort();
        }

        return "http://127.0.0.1:" + port + "/api/page";
    }

    private static AudioSegment segment(int talkgroup)
    {
        AudioSegment segment = new AudioSegment(new AliasList("test"), 0);
        segment.addIdentifier(new AMTalkgroup(talkgroup));
        return segment;
    }
}
