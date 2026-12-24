package com.anurag.ferry;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.Closeable;
import java.io.DataInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Base64;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** Minimal WebSocket client (RFC 6455, no extensions), so the app needs no libraries. */
final class WsClient implements Closeable {
    private static final int MAX_MESSAGE = 4 << 20;
    private final Socket sock;
    private final DataInputStream in;
    private final OutputStream out;
    private final SecureRandom rnd = new SecureRandom();

    WsClient(URI uri, String bearer, int timeoutMs) throws IOException {
        boolean tls = "wss".equals(uri.getScheme());
        int port = uri.getPort() > 0 ? uri.getPort() : tls ? 443 : 80;
        Socket s = new Socket();
        try {
            s.connect(new InetSocketAddress(uri.getHost(), port), timeoutMs);
            s.setSoTimeout(timeoutMs);
            s.setTcpNoDelay(true);
            if (tls) {
                SSLSocket t = (SSLSocket) ((SSLSocketFactory) SSLSocketFactory.getDefault())
                        .createSocket(s, uri.getHost(), port, true);
                s = t;
                SSLParameters p = t.getSSLParameters();
                p.setEndpointIdentificationAlgorithm("HTTPS");   // check the host name too
                t.setSSLParameters(p);
                t.startHandshake();
            }
            sock = s;
            in = new DataInputStream(new BufferedInputStream(s.getInputStream(), 65536));
            out = new BufferedOutputStream(s.getOutputStream(), 65536);
            handshake(uri, bearer);
        } catch (IOException | RuntimeException e) {
            s.close();
            throw e;
        }
    }

    private void handshake(URI uri, String bearer) throws IOException {
        byte[] k = new byte[16];
        rnd.nextBytes(k);
        String key = Base64.getEncoder().encodeToString(k);
        out.write(("GET " + uri.getPath() + " HTTP/1.1\r\nHost: " + uri.getAuthority()
                + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: "
                + key + "\r\nAuthorization: Bearer " + bearer + "\r\nUser-Agent: ferry\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII));
        out.flush();
        String status = line();
        String accept = null;
        for (String l = line(); !l.isEmpty(); l = line()) {
            int c = l.indexOf(':');
            if (c > 0 && l.substring(0, c).equalsIgnoreCase("Sec-WebSocket-Accept")) accept = l.substring(c + 1).trim();
        }
        if (!status.startsWith("HTTP/1.1 101")) throw new IOException("relay said: " + status);
        try {
            String want = Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-1")
                    .digest((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").getBytes(StandardCharsets.US_ASCII)));
            if (!want.equals(accept)) throw new IOException("not a websocket");
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IOException(e);
        }
    }

    private String line() throws IOException {
        StringBuilder sb = new StringBuilder();
        for (int c = in.readUnsignedByte(); c != '\n'; c = in.readUnsignedByte()) {
            if (c != '\r') sb.append((char) c);
            if (sb.length() > 16384) throw new IOException("header line too long");
        }
        return sb.toString();
    }

    void setReadTimeout(int ms) throws IOException { sock.setSoTimeout(ms); }

    void send(String text) throws IOException { frame(1, text.getBytes(StandardCharsets.UTF_8)); }

    void send(byte[] data) throws IOException { frame(2, data); }

    private synchronized void frame(int op, byte[] data) throws IOException {
        int n = data.length;
        out.write(0x80 | op);
        if (n < 126) {
            out.write(0x80 | n);
        } else if (n < 65536) {
            out.write(0x80 | 126);
            out.write(n >> 8);
            out.write(n);
        } else {
            out.write(0x80 | 127);
            for (int i = 0; i < 4; i++) out.write(0);
            for (int i = 24; i >= 0; i -= 8) out.write(n >> i);
        }
        byte[] mask = new byte[4];
        rnd.nextBytes(mask);
        out.write(mask);
        byte[] m = new byte[n];
        for (int i = 0; i < n; i++) m[i] = (byte) (data[i] ^ mask[i & 3]);
        out.write(m);
        out.flush();
    }

    /** The next message: a String or a byte[]. Answers pings; throws when the connection ends. */
    Object read() throws IOException {
        byte[] msg = new byte[0];
        int type = 0;
        while (true) {
            int b0 = in.readUnsignedByte(), b1 = in.readUnsignedByte();
            int op = b0 & 15;
            long n = b1 & 127;
            if (n == 126) n = in.readUnsignedShort();
            else if (n == 127) n = in.readLong();
            if ((b1 & 128) != 0 || n < 0 || n + msg.length > MAX_MESSAGE) throw new IOException("bad websocket frame");
            byte[] d = new byte[(int) n];
            in.readFully(d);
            if (op == 8) throw new IOException("closed by the relay"
                    + (d.length >= 2 ? " (" + ((d[0] & 255) << 8 | d[1] & 255) + ")" : ""));
            if (op == 9) frame(10, d);
            if (op >= 8) continue;
            if (op != 0) type = op;
            if (msg.length == 0) {
                msg = d;
            } else {
                byte[] j = java.util.Arrays.copyOf(msg, msg.length + d.length);
                System.arraycopy(d, 0, j, msg.length, d.length);
                msg = j;
            }
            if ((b0 & 128) != 0) return type == 1 ? new String(msg, StandardCharsets.UTF_8) : msg;
        }
    }

    @Override public void close() {
        try { sock.close(); } catch (IOException ignored) { }
    }
}
