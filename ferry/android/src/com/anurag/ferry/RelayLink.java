package com.anurag.ferry;

import android.content.Context;
import android.os.Build;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.net.URI;
import java.security.GeneralSecurityException;
import org.json.JSONException;
import org.json.JSONObject;

/** The phone's end of the relay link: an outgoing connection that works on any network. */
final class RelayLink {
    interface Events {
        void onRelayFrame(Frame f);
        void onRelayState();
    }

    private static final int READ_TIMEOUT = 75000;   // we ping every 25 s and the relay answers

    private final Context c;
    private final Events events;
    private final Object wake = new Object();
    private final PowerManager.WakeLock wakeLock;
    private volatile boolean running = true, kicked;
    private volatile WsClient ws;
    private volatile RelaySession session;
    private volatile long lastRead;
    final Outbox outbox;
    private final Installer installer;

    RelayLink(Context c, Events events) {
        this.c = c;
        this.events = events;
        wakeLock = c.getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ferry:relay");
        wakeLock.setReferenceCounted(false);
        outbox = new Outbox(c, this);
        installer = new Installer(c, this);
    }

    void start() {
        new Thread(this::loop, "relay").start();
        new Thread(this::pinger, "relay-ping").start();
        outbox.start();
    }

    void stop() {
        running = false;
        outbox.stop();
        reconnect();
    }

    boolean isOnline() { return ws != null; }

    boolean isReady() {
        RelaySession s = session;
        return s != null && s.isReady();
    }

    /** Keeps the CPU awake long enough to finish what was just started. */
    void stayAwake(long ms) { wakeLock.acquire(ms); }

    /** Network, screen or alarm woke us: reconnect if the connection went quiet while we slept. */
    void check() {
        stayAwake(20000);
        if (ws == null || SystemClock.elapsedRealtime() - lastRead > READ_TIMEOUT) reconnect();
        else ping();
    }

    void reconnect() {
        kicked = true;
        WsClient w = ws;
        if (w != null) w.close();
        synchronized (wake) { wake.notifyAll(); }
    }

    private void ping() {
        WsClient w = ws;
        if (w == null) return;
        new Thread(() -> {
            try { w.send("ping"); } catch (IOException e) { w.close(); }
        }, "relay-ping-now").start();
    }

    private void pinger() {
        while (running) {
            SystemClock.sleep(25000);
            WsClient w = ws;
            if (w == null) continue;
            try { w.send("ping"); } catch (IOException e) { w.close(); }
        }
    }

    private void loop() {
        long backoff = 1000;
        while (running) {
            String url = Prefs.relay(c);
            if (!url.isEmpty()) {
                kicked = false;
                try (WsClient w = new WsClient(URI.create(url + "/phone"), RelaySession.auth(Prefs.token(c)), 15000)) {
                    w.setReadTimeout(READ_TIMEOUT);
                    lastRead = SystemClock.elapsedRealtime();
                    ws = w;
                    backoff = 1000;
                    Log.i(LinkService.TAG, "relay: online");
                    events.onRelayState();
                    while (running) {
                        Object m = w.read();
                        lastRead = SystemClock.elapsedRealtime();
                        message(w, m);
                    }
                } catch (IOException | GeneralSecurityException | JSONException | RuntimeException e) {
                    Log.i(LinkService.TAG, "relay: offline: " + e);
                } finally {
                    ws = null;
                    drop();
                }
            }
            synchronized (wake) {
                if (running && !kicked) {
                    try { wake.wait(url.isEmpty() ? 60000 : backoff); } catch (InterruptedException ignored) { }
                }
            }
            backoff = Math.min(backoff * 2, 30000);
        }
    }

    private void drop() {
        session = null;
        outbox.onDisconnected();
        events.onRelayState();
    }

    private void message(WsClient w, Object m) throws IOException, GeneralSecurityException, JSONException {
        if (m instanceof String) {
            if ("up".equals(m)) {
                drop();
                RelaySession s = new RelaySession(Prefs.token(c), "phone");
                session = s;
                w.send(s.hello(Frame.obj("v", 1, "n", s.mine, "model", Build.MODEL,
                        "app", Installer.version(c)).toString()));
            } else if ("down".equals(m)) {
                drop();
            }
            return;
        }
        byte[] b = (byte[]) m;
        RelaySession s = session;
        if (s == null || b.length == 0) return;
        if (b[0] == RelaySession.HELLO) {
            s.begin(new JSONObject(s.openHello(b)).getString("n"));
            Log.i(LinkService.TAG, "relay: connected to Mac");
            outbox.onConnected();
            events.onRelayState();
            return;
        }
        if (!s.isReady()) return;   // still from the previous session
        byte[] whole = s.open(b);
        if (whole == null) return;
        Frame f = Frame.read(new DataInputStream(new ByteArrayInputStream(whole)));
        switch (f.type()) {
            case "ping": send(Frame.obj("t", "pong"), null); break;
            case "pong": break;
            case "want": case "got": case "done": case "refuse": outbox.onReply(f.h); break;
            case "offer": case "part": installer.handle(f); break;
            default: events.onRelayFrame(f);
        }
    }

    boolean send(JSONObject h, byte[] data) {
        WsClient w = ws;
        RelaySession s = session;
        if (w == null || s == null || !s.isReady()) return false;
        try {
            ByteArrayOutputStream bo = new ByteArrayOutputStream((data == null ? 0 : data.length) + 512);
            Frame.write(new DataOutputStream(bo), h, data);
            synchronized (s) {      // pieces of one frame stay together, in counter order
                for (byte[] piece : s.seal(bo.toByteArray())) w.send(piece);
            }
            return true;
        } catch (IOException | GeneralSecurityException e) {
            Log.w(LinkService.TAG, "relay: send failed: " + e);
            w.close();
            return false;
        }
    }
}
