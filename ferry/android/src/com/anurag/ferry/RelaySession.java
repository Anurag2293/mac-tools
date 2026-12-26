package com.anurag.ferry;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/** End-to-end encryption between this phone and the Mac. Twin of Session in hub/relay.py, which
 *  explains the design. */
final class RelaySession {
    static final int HELLO = 0, FINAL = 1, MORE = 2;
    static final int PIECE = 512 << 10;
    static final int MAX_MESSAGE = 72 << 20;

    final String mine = hex(random(16));
    private final String token, role, peer;
    private byte[] tx, rx;
    private long sent, received;
    private final ByteArrayOutputStream partial = new ByteArrayOutputStream();
    private volatile boolean ready;

    RelaySession(String token, String role) {
        this.token = token;
        this.role = role;
        this.peer = role.equals("mac") ? "phone" : "mac";
    }

    static String auth(String token) throws GeneralSecurityException { return hex(hmac(token, "ferry relay auth v1")); }

    boolean isReady() { return ready; }

    /** `json` must carry `mine` as "n". */
    byte[] hello(String json) throws GeneralSecurityException {
        byte[] nonce = random(12);
        byte[] c = gcm(Cipher.ENCRYPT_MODE, hmac(token, "ferry relay hello v1"), nonce, role.getBytes(StandardCharsets.UTF_8),
                json.getBytes(StandardCharsets.UTF_8), 0);
        return ByteBuffer.allocate(13 + c.length).put((byte) HELLO).put(nonce).put(c).array();
    }

    String openHello(byte[] msg) throws GeneralSecurityException {
        if (ready) throw new GeneralSecurityException("second hello in one session");  // would restart the nonce counters
        return new String(gcm(Cipher.DECRYPT_MODE, hmac(token, "ferry relay hello v1"), Arrays.copyOfRange(msg, 1, 13),
                peer.getBytes(StandardCharsets.UTF_8), msg, 13), StandardCharsets.UTF_8);
    }

    void begin(String theirs) throws GeneralSecurityException {
        if (ready) throw new GeneralSecurityException("session already started");
        String m = role.equals("mac") ? mine : theirs, p = role.equals("mac") ? theirs : mine;
        tx = hmac(token, "ferry relay session v1|" + m + "|" + p + "|" + role);
        rx = hmac(token, "ferry relay session v1|" + m + "|" + p + "|" + peer);
        ready = true;
    }

    List<byte[]> seal(byte[] frame) throws GeneralSecurityException {
        List<byte[]> out = new ArrayList<>();
        for (int i = 0; i < frame.length; i += PIECE) {
            int n = Math.min(PIECE, frame.length - i);
            byte kind = (byte) (i + n < frame.length ? MORE : FINAL);
            byte[] c = gcm(Cipher.ENCRYPT_MODE, tx, counter(sent++), new byte[]{kind}, Arrays.copyOfRange(frame, i, i + n), 0);
            out.add(ByteBuffer.allocate(1 + c.length).put(kind).put(c).array());
        }
        return out;
    }

    /** The whole frame once its last piece is in, else null. */
    byte[] open(byte[] msg) throws GeneralSecurityException {
        byte[] d = gcm(Cipher.DECRYPT_MODE, rx, counter(received++), new byte[]{msg[0]}, msg, 1);
        if (partial.size() + d.length > MAX_MESSAGE) throw new GeneralSecurityException("message too large");
        partial.write(d, 0, d.length);
        if (msg[0] == MORE) return null;
        byte[] frame = partial.toByteArray();
        partial.reset();
        return frame;
    }

    private static byte[] counter(long n) { return ByteBuffer.allocate(12).putInt(0).putLong(n).array(); }

    private static byte[] gcm(int mode, byte[] key, byte[] nonce, byte[] aad, byte[] data, int from) throws GeneralSecurityException {
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(mode, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        c.updateAAD(aad);
        return c.doFinal(data, from, data.length - from);
    }

    private static byte[] hmac(String token, String label) throws GeneralSecurityException {
        Mac m = Mac.getInstance("HmacSHA256");
        m.init(new SecretKeySpec(token.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        return m.doFinal(label.getBytes(StandardCharsets.UTF_8));
    }

    private static byte[] random(int n) {
        byte[] b = new byte[n];
        new SecureRandom().nextBytes(b);
        return b;
    }

    static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02x", x));
        return sb.toString();
    }
}
