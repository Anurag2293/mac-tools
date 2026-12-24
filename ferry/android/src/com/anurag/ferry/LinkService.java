package com.anurag.ferry;

import android.app.AlarmManager;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONException;
import org.json.JSONObject;

/** Runs all the time: keeps the relay link up and moves the clipboard and live screenshots over it. */
public class LinkService extends Service implements RelayLink.Events {
    static final String TAG = "Ferry";
    static final String CHANNEL = "link";
    static final String ACTION_RECONNECT = "com.anurag.ferry.RECONNECT";
    static final String ACTION_CHECK = "com.anurag.ferry.CHECK";
    private static final long CHECK_EVERY = AlarmManager.INTERVAL_FIFTEEN_MINUTES;

    static volatile LinkService instance;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService sendQueue = Executors.newSingleThreadExecutor();
    private ClipboardManager clipboard;
    private ClipWatcher watcher;
    RelayLink relay;
    private Updates updates;
    private Frame waitingClip;       // latest copy the Mac has not received yet (sendQueue only)
    private volatile long lastCopyAt;
    private final BroadcastReceiver screenOn = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) { relay.check(); }
    };
    private final ConnectivityManager.NetworkCallback netCallback = new ConnectivityManager.NetworkCallback() {
        @Override public void onAvailable(Network n) { relay.reconnect(); }
        @Override public void onLost(Network n) { relay.reconnect(); }
    };
    private final ClipboardManager.OnPrimaryClipChangedListener clipListener = () -> onClipChangedHint("listener");

    // Echo suppression: what we last put on the phone clipboard ourselves.
    volatile long lastSetAt;
    volatile String lastSetText;
    // Our own clipboard reads log the same "Denying clipboard access" line if focus is lost.
    static volatile long lastOwnRead;

    static void noteOwnRead() { lastOwnRead = System.currentTimeMillis(); }
    private long lastTrigger;

    static void start(Context c) {
        try {
            c.startForegroundService(new Intent(c, LinkService.class));
        } catch (RuntimeException e) {
            Log.w(TAG, "could not start service: " + e);
        }
    }

    static boolean isConnected() {
        LinkService s = instance;
        return s != null && s.relay.isReady();
    }

    static boolean autoClipReady() {
        LinkService s = instance;
        return s != null && s.watcher.isVerified();
    }

    /** Our screen is in front: Android shows the log access question only now. */
    static void onUiVisible() {
        LinkService s = instance;
        if (s != null && Prefs.on(s, Prefs.CLIPBOARD)) s.watcher.restartIfUnverified();
    }

    /** A feature was switched on or off, or got its permission. */
    static void featuresChanged() {
        LinkService s = instance;
        if (s == null) return;
        s.relay.outbox.poke();
        s.updateNotification();
        s.updates.checkSoon();
        onUiVisible();
    }

    void watcherStateChanged() { updateNotification(); }

    @Override public IBinder onBind(Intent i) { return null; }

    @Override public void onCreate() {
        super.onCreate();
        relay = new RelayLink(this, this);
        updates = new Updates(this);
        watcher = new ClipWatcher(this);
        instance = this;
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Connection to Mac", NotificationManager.IMPORTANCE_MIN));
        startForeground(1, buildNotification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);

        clipboard = getSystemService(ClipboardManager.class);
        clipboard.addPrimaryClipChangedListener(clipListener);
        watcher.start();
        ShotService.ensureOff(this);
        relay.start();
        getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(netCallback);
        registerReceiver(screenOn, new IntentFilter(Intent.ACTION_SCREEN_ON));
        scheduleCheck();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_RECONNECT.equals(intent.getAction())) {
            relay.reconnect();
        } else if (intent != null && ACTION_CHECK.equals(intent.getAction())) {
            relay.check();
            updates.checkSoon();
            scheduleCheck();
        }
        return START_STICKY;
    }

    /** While the phone sleeps nothing else notices a connection that died; this does. Also looks for app updates. */
    private void scheduleCheck() {
        getSystemService(AlarmManager.class).setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP,
                SystemClock.elapsedRealtime() + CHECK_EVERY,
                PendingIntent.getForegroundService(this, 3, new Intent(this, LinkService.class).setAction(ACTION_CHECK),
                        PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
    }

    @Override public void onDestroy() {
        relay.stop();
        unregisterReceiver(screenOn);
        watcher.stop();
        clipboard.removePrimaryClipChangedListener(clipListener);
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(netCallback);
        instance = null;
        super.onDestroy();
    }

    // --- messages --------------------------------------------------------------------------

    @Override public void onRelayState() {
        updateNotification();
        if (relay.isReady()) sendQueue.execute(this::flushClip);
    }

    void send(JSONObject h, byte[] data) {
        sendQueue.execute(() -> relay.send(h, data));
    }

    /** The latest copy is kept until the Mac can take it; older ones are not worth sending. */
    private void sendClip(JSONObject h, byte[] data) {
        lastCopyAt = System.currentTimeMillis();
        try { h.put("ts", lastCopyAt); } catch (JSONException ignored) { }
        sendQueue.execute(() -> {
            waitingClip = new Frame(h, data);
            flushClip();
        });
    }

    private void flushClip() {
        if (waitingClip != null && relay.send(waitingClip.h, waitingClip.data)) waitingClip = null;
    }

    @Override public void onRelayFrame(Frame f) {
        String id = f.h.optString("id");
        switch (f.type()) {
            case "clip":
                if (takesClip(f)) setClipText(f.h.optString("text"));
                break;
            case "clip_img":
                if (takesClip(f) && f.data != null) setClipImage(f.h.optString("mime", "image/png"), f.data);
                break;
            case "shot":
                if (!Prefs.on(this, Prefs.LIVE)) {
                    send(Frame.obj("t", "shot", "id", id, "ok", false, "err", "Live view is off in the Ferry app"), null);
                    break;
                }
                ShotService.capture(this, (png, err) -> {
                    if (png != null) send(Frame.obj("t", "shot", "id", id, "ok", true), png);
                    else send(Frame.obj("t", "shot", "id", id, "ok", false, "err", err), null);
                });
                break;
            case "apps":
                send(Frame.obj("t", "apps", "id", id, "apps", Installer.describe(this, f.h.optJSONArray("pkgs"))), null);
                break;
            case "updates":
                updates.handle(f.h, this);
                break;
            case "adb":
                AdbPort.open(this, (port, err) -> send(Frame.obj("t", "adb", "id", id, "port", port,
                        "err", err == null ? "" : err), null));
                break;
            default:
                Log.w(TAG, "unknown message " + f.type());
        }
    }

    private boolean takesClip(Frame f) {
        return Prefs.on(this, Prefs.CLIPBOARD) && f.h.optLong("ts", Long.MAX_VALUE) >= lastCopyAt;  // not older than ours
    }

    // --- clipboard: Mac -> phone ------------------------------------------------------------

    private void setClipText(String text) {
        main.post(() -> {
            lastSetText = text;
            lastSetAt = System.currentTimeMillis();
            clipboard.setPrimaryClip(ClipData.newPlainText("From Mac", text));
        });
    }

    private void setClipImage(String mime, byte[] data) {
        try {
            File dir = new File(getCacheDir(), "clip");
            dir.mkdirs();
            File[] old = dir.listFiles();
            if (old != null && old.length > 5) {
                Arrays.sort(old, (a, b) -> Long.compare(a.lastModified(), b.lastModified()));
                for (int i = 0; i < old.length - 5; i++) old[i].delete();
            }
            String ext = mime.endsWith("jpeg") ? "jpg" : "png";
            File f = new File(dir, "mac-" + System.currentTimeMillis() + "." + ext);
            try (FileOutputStream fo = new FileOutputStream(f)) { fo.write(data); }
            Uri uri = Uri.parse("content://com.anurag.ferry.clip/" + f.getName());
            main.post(() -> {
                lastSetText = null;
                lastSetAt = System.currentTimeMillis();
                clipboard.setPrimaryClip(ClipData.newUri(getContentResolver(), "Image from Mac", uri));
            });
        } catch (IOException e) {
            Log.w(TAG, "image clip failed: " + e);
        }
    }

    // --- clipboard: phone -> Mac ------------------------------------------------------------

    /** Something changed the clipboard (seen in logcat or via our listener). Read it if we can. */
    void onClipChangedHint(String source) {
        if (!Prefs.on(this, Prefs.CLIPBOARD)) return;
        long now = System.currentTimeMillis();
        if (now - lastSetAt < 2000 || now - lastOwnRead < 1500 || now - lastTrigger < 700) return;
        lastTrigger = now;
        PowerManager pm = getSystemService(PowerManager.class);
        KeyguardManager km = getSystemService(KeyguardManager.class);
        if (!pm.isInteractive() || km.isKeyguardLocked()) return;  // Android refuses reads while locked
        main.post(() -> {
            try {
                startActivity(new Intent(this, ClipReadActivity.class)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_NO_ANIMATION
                                | Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS));
            } catch (RuntimeException e) {
                Log.w(TAG, "could not open clipboard reader (" + source + "): " + e);
            }
        });
    }

    /** Returns false if it was an echo of what the Mac just sent us. */
    boolean sendClipText(String text, boolean share) { return sendClipText(text, share, false); }

    boolean sendClipText(String text, boolean share, boolean sensitive) {
        if (!share && text.equals(lastSetText) && System.currentTimeMillis() - lastSetAt < 10000) return false;
        sendClip(Frame.obj("t", "clip", "text", text, "share", share, "sensitive", sensitive), null);
        return true;
    }

    void sendClipImage(String mime, byte[] data) {
        sendClip(Frame.obj("t", "clip_img", "mime", mime), data);
    }

    // --- notification -------------------------------------------------------------------------

    private void updateNotification() {
        main.post(() -> getSystemService(NotificationManager.class).notify(1, buildNotification()));
    }

    private Notification buildNotification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        PendingIntent sendClip = PendingIntent.getActivity(this, 1,
                new Intent(this, ClipReadActivity.class).putExtra("manual", true)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder b = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_ferry_mono)
                .setContentTitle(isConnected() ? "Connected" : "Mac offline")
                .setContentIntent(open)
                .addAction(new Notification.Action.Builder(null, "Send clipboard", sendClip).build())
                .setOngoing(true)
                .setShowWhen(false);
        if (Prefs.on(this, Prefs.CLIPBOARD) && ClipWatcher.canReadLogs(this) && !watcher.isVerified())
            b.setContentText("Clipboard: tap to allow");
        return b.build();
    }
}
