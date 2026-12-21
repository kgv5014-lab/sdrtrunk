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

package io.github.dsheirer.audio.broadcast.rdioscanner;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Call uploads that go out on a kept-alive connection the server has just closed (the transcriber's uvicorn closed
 * idle connections after 5 s, Java's client keeps them 30 s). The stand-in server is a plain socket server on
 * 127.0.0.1 that closes a connection without answering when the script says so, which is what the client sees
 * when the server's keep-alive timer closes the connection just as the upload arrives.
 */
public class UploadRetryTest
{
    private static final String IMPORTED = "Call imported successfully.";
    private StandInServer mServer;

    @AfterEach
    public void stopServer() throws IOException
    {
        if(mServer != null)
        {
            mServer.close();
        }
    }

    @Test
    public void staleKeptAliveConnectionFailsWithTheLiveLogMessageWithoutRetry() throws Exception
    {
        //Connection 1: the first upload is answered, the second (on the kept-alive connection) is dropped unanswered
        mServer = new StandInServer((connection, request) -> connection == 1 && request == 2 ? null : 200);
        HttpClient client = RdioScannerBroadcaster.newHttpClient();

        HttpResponse<String> first = client.send(upload(), HttpResponse.BodyHandlers.ofString());
        assertEquals(IMPORTED, first.body());

        ExecutionException failed = assertThrows(ExecutionException.class,
            () -> client.sendAsync(upload(), HttpResponse.BodyHandlers.ofString()).get(20, TimeUnit.SECONDS));
        assertInstanceOf(IOException.class, failed.getCause());
        assertEquals("HTTP/1.1 header parser received no bytes", failed.getCause().getMessage());
        assertEquals(List.of("1/1", "1/2"), mServer.requests(), "Java's client does not repeat a POST itself");
        client.shutdownNow();
    }

    @Test
    public void staleKeptAliveConnectionUploadSucceedsOnTheRetry() throws Exception
    {
        mServer = new StandInServer((connection, request) -> connection == 1 && request == 2 ? null : 200);
        HttpClient client = RdioScannerBroadcaster.newHttpClient();
        AtomicInteger freshClients = new AtomicInteger();

        UploadRetry.Outcome first = UploadRetry.send(client, () -> {
            freshClients.incrementAndGet();
            return RdioScannerBroadcaster.newHttpClient();
        }, upload()).get(20, TimeUnit.SECONDS);
        assertFalse(first.retried(), "a good first try is not sent again");
        assertEquals(0, freshClients.get());

        UploadRetry.Outcome outcome = UploadRetry.send(client, () -> {
            freshClients.incrementAndGet();
            return RdioScannerBroadcaster.newHttpClient();
        }, upload()).get(20, TimeUnit.SECONDS);

        assertTrue(outcome.retried());
        assertNull(outcome.error());
        assertEquals(200, outcome.response().statusCode());
        assertEquals(IMPORTED, outcome.response().body());
        assertEquals("HTTP/1.1 header parser received no bytes", UploadRetry.unwrap(outcome.firstError()).getMessage());
        assertEquals(1, freshClients.get());
        //The retry went out on a new connection (2), not on another kept-alive one, marked as a retry
        assertEquals(List.of("1/1", "1/2", "2/1 retry"), mServer.requests());
        assertEquals(3, mServer.mIds.size());
        assertFalse(mServer.mIds.get(0).equals(mServer.mIds.get(1)));
        assertEquals(mServer.mIds.get(1), mServer.mIds.get(2));
        client.shutdownNow();
    }

    @Test
    public void retryThatAlsoFailsIsReportedOnce() throws Exception
    {
        mServer = new StandInServer((connection, request) -> null);
        HttpClient client = RdioScannerBroadcaster.newHttpClient();

        UploadRetry.Outcome outcome = UploadRetry.send(client, RdioScannerBroadcaster::newHttpClient, upload())
            .get(20, TimeUnit.SECONDS);

        assertTrue(outcome.retried());
        assertNull(outcome.response());
        assertNotNull(outcome.error());
        assertTrue(UploadRetry.isNoAnswer(outcome.error()));
        assertEquals(List.of("1/1", "2/1 retry"), mServer.requests(), "sent twice, never a third time");
        client.shutdownNow();
    }

    @Test
    public void httpErrorAnswerIsNeverRetried() throws Exception
    {
        mServer = new StandInServer((connection, request) -> 500);
        HttpClient client = RdioScannerBroadcaster.newHttpClient();
        AtomicInteger freshClients = new AtomicInteger();

        UploadRetry.Outcome outcome = UploadRetry.send(client, () -> {
            freshClients.incrementAndGet();
            return RdioScannerBroadcaster.newHttpClient();
        }, upload()).get(20, TimeUnit.SECONDS);

        assertFalse(outcome.retried());
        assertNull(outcome.error());
        assertEquals(500, outcome.response().statusCode());
        assertEquals(0, freshClients.get());
        assertEquals(List.of("1/1"), mServer.requests());
        client.shutdownNow();
    }

    @Test
    public void unansweredUploadTimesOutWithoutRetry() throws Exception
    {
        mServer = new StandInServer((connection, request) -> 0);
        try(HttpClient client = RdioScannerBroadcaster.newHttpClient())
        {
            HttpRequest request = HttpRequest.newBuilder(upload(), (name, value) -> true)
                .timeout(java.time.Duration.ofSeconds(2)).build();
            var outcome = UploadRetry.send(client, RdioScannerBroadcaster::newHttpClient, request)
                .get(10, TimeUnit.SECONDS);
            assertInstanceOf(HttpTimeoutException.class, UploadRetry.unwrap(outcome.error()));
            assertFalse(outcome.retried());
            assertEquals(List.of("1/1"), mServer.requests());
        }
    }

    @Test
    public void onlyConnectionFailuresCountAsNoAnswer()
    {
        assertTrue(UploadRetry.isNoAnswer(new IOException("HTTP/1.1 header parser received no bytes")));
        assertTrue(UploadRetry.isNoAnswer(new CompletionException(new IOException("connection reset"))));
        assertFalse(UploadRetry.isNoAnswer(new IOException("incomplete response body")));
        assertFalse(UploadRetry.isNoAnswer(new javax.net.ssl.SSLException("invalid certificate")));
        assertFalse(UploadRetry.isNoAnswer(new HttpTimeoutException("request timed out")));
        assertFalse(UploadRetry.isNoAnswer(new CompletionException(new IllegalStateException("bug"))));
    }

    /**
     * An Rdio Scanner style multipart upload to the stand-in server
     */
    private HttpRequest upload()
    {
        RdioScannerBuilder body = new RdioScannerBuilder();
        body.addPart(FormField.KEY, "test-key")
            .addPart(FormField.SYSTEM, 11)
            .addAudioName("20261219_120000Test_Channel.mp3")
            .addFile(new byte[4096])
            .addPart(FormField.DATE_TIME, 1797000000L)
            .addPart(FormField.TALKGROUP_ID, "1203");

        return HttpRequest.newBuilder()
            .uri(URI.create("http://127.0.0.1:" + mServer.port() + "/api/call-upload"))
            .header("Content-Type", "multipart/form-data; boundary=" + body.getBoundary())
            .header("User-Agent", "sdrtrunk")
            .POST(body.build())
            .build();
    }

    /**
     * What the stand-in server does with the request-th request on the connection-th connection (both from 1): an
     * HTTP status to answer with, or null to close the connection without answering.
     */
    private interface Script
    {
        Integer answer(int connection, int request);
    }

    /**
     * A plain HTTP/1.1 server on 127.0.0.1 (keep-alive, Content-Length bodies) that follows a script
     */
    private static class StandInServer implements AutoCloseable
    {
        private final ServerSocket mServerSocket;
        private final Script mScript;
        private final List<String> mIds = Collections.synchronizedList(new ArrayList<>());
        private final List<String> mRequests = Collections.synchronizedList(new ArrayList<>());
        private final List<Socket> mSockets = Collections.synchronizedList(new ArrayList<>());
        private final AtomicInteger mConnections = new AtomicInteger();

        StandInServer(Script script) throws IOException
        {
            mScript = script;
            mServerSocket = new ServerSocket(0, 50, InetAddress.getLoopbackAddress());
            Thread acceptor = new Thread(this::accept, "stand-in-upload-server");
            acceptor.setDaemon(true);
            acceptor.start();
        }

        int port()
        {
            return mServerSocket.getLocalPort();
        }

        List<String> requests()
        {
            synchronized(mRequests)
            {
                return new ArrayList<>(mRequests);
            }
        }

        private void accept()
        {
            while(!mServerSocket.isClosed())
            {
                try
                {
                    Socket socket = mServerSocket.accept();
                    mSockets.add(socket);
                    int connection = mConnections.incrementAndGet();
                    Thread handler = new Thread(() -> serve(socket, connection), "stand-in-connection-" + connection);
                    handler.setDaemon(true);
                    handler.start();
                }
                catch(IOException e)
                {
                    return;
                }
            }
        }

        private void serve(Socket socket, int connection)
        {
            try(socket; InputStream in = socket.getInputStream(); OutputStream out = socket.getOutputStream())
            {
                for(int request = 1; ; request++)
                {
                    String headers = readHeaders(in);

                    if(headers == null)
                    {
                        return; //the client closed the connection
                    }

                    in.readNBytes(contentLength(headers));
                    headers.lines().filter(line -> line.regionMatches(true, 0, UploadRetry.ID_HEADER + ":",
                        0, UploadRetry.ID_HEADER.length() + 1))
                        .map(line -> line.substring(line.indexOf(':') + 1).trim()).forEach(mIds::add);
                    boolean retry = headers.toLowerCase(Locale.ROOT)
                        .contains("\r\n" + UploadRetry.RETRY_HEADER.toLowerCase(Locale.ROOT) + ": 1\r\n");
                    mRequests.add(connection + "/" + request + (retry ? " retry" : ""));
                    Integer status = mScript.answer(connection, request);

                    if(status == null)
                    {
                        return; //closed without answering, as a server whose keep-alive just ran out
                    }

                    if(status == 0)
                    {
                        in.read(); // Wait for the client to abandon the stalled exchange
                        return;
                    }

                    byte[] body = (status == 200 ? IMPORTED : "Server error").getBytes(StandardCharsets.UTF_8);
                    out.write(("HTTP/1.1 " + status + (status == 200 ? " OK" : " Internal Server Error") + "\r\n" +
                        "Content-Type: text/plain; charset=utf-8\r\nContent-Length: " + body.length + "\r\n\r\n")
                        .getBytes(StandardCharsets.US_ASCII));
                    out.write(body);
                    out.flush();
                }
            }
            catch(IOException e)
            {
                //connection gone
            }
        }

        private static String readHeaders(InputStream in) throws IOException
        {
            ByteArrayOutputStream headers = new ByteArrayOutputStream();
            int matched = 0;
            int b;

            while((b = in.read()) != -1)
            {
                headers.write(b);
                matched = (b == "\r\n\r\n".charAt(matched)) ? matched + 1 : (b == '\r' ? 1 : 0);

                if(matched == 4)
                {
                    return headers.toString(StandardCharsets.ISO_8859_1);
                }
            }

            return null;
        }

        private static int contentLength(String headers)
        {
            for(String line : headers.split("\r\n"))
            {
                if(line.toLowerCase(Locale.ROOT).startsWith("content-length:"))
                {
                    return Integer.parseInt(line.substring("content-length:".length()).trim());
                }
            }

            throw new IllegalStateException("The stand-in server expects a Content-Length body: " + headers);
        }

        @Override
        public void close() throws IOException
        {
            mServerSocket.close();

            synchronized(mSockets)
            {
                for(Socket socket : mSockets)
                {
                    socket.close();
                }
            }
        }
    }
}
