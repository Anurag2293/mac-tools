package com.anurag.ferry;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.Files;
import java.security.MessageDigest;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Installs APKs: what the Mac sends (`ferry install`, while the Apps switch is on, and this app itself
 *  with `ferry app update`) and what Updates found. Android checks signatures and asks when it must. */
final class Installer {
    private static final long MAX_APK = 1L << 30;
    private final Context c;
    private final RelayLink link;
    private final File dir;
    private JSONObject offer;
    private File part;

    Installer(Context c, RelayLink link) {
        this.c = c;
        this.link = link;
        dir = new File(c.getCacheDir(), "apks");
        dir.mkdirs();
    }

    static long version(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode();
        } catch (PackageManager.NameNotFoundException e) {
            return 0;
        }
    }

    /** What the Mac needs to know about these packages before it sends anything. */
    static JSONObject describe(Context c, JSONArray packages) {
        JSONObject out = new JSONObject();
        PackageManager pm = c.getPackageManager();
        for (int i = 0; packages != null && i < packages.length(); i++) {
            String p = packages.optString(i);
            try {
                PackageInfo info = pm.getPackageInfo(p, PackageManager.GET_SIGNING_CERTIFICATES);
                out.put(p, Frame.obj("version", info.getLongVersionCode(), "name", String.valueOf(info.versionName),
                        "cert", cert(info)));
            } catch (PackageManager.NameNotFoundException ignored) {   // not installed
            } catch (JSONException e) {
                Log.w(LinkService.TAG, "describe " + p + ": " + e);
            }
        }
        return out;
    }

    /** SHA-256 of the certificate an app is signed with. */
    static String cert(PackageInfo info) {
        if (info.signingInfo == null) return "none";
        try {
            return RelaySession.hex(MessageDigest.getInstance("SHA-256").digest(info.signingInfo.getApkContentsSigners()[0].toByteArray()));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    void handle(Frame f) throws IOException {
        String id = f.h.optString("id");
        if (f.type().equals("offer")) {
            offer = null;
            boolean self = "apk".equals(f.h.optString("kind"));
            long size = f.h.optLong("length");
            String no = !self && !"app".equals(f.h.optString("kind")) ? "unknown kind of file"
                    : !self && !Prefs.on(c, Prefs.APPS) ? "Apps is off in the Ferry app"
                    : size <= 0 || size > MAX_APK ? "too large" : null;
            if (no != null) {
                link.send(Frame.obj("t", "refuse", "id", id, "err", no), null);
                return;
            }
            offer = f.h;
            part = new File(dir, Integer.toHexString(id.hashCode()) + ".apk");
            File[] old = dir.listFiles();
            if (old != null) for (File o : old) if (!o.equals(part)) o.delete();
            if (part.length() > size) part.delete();
            if (part.length() == size) received();
            else link.send(Frame.obj("t", "want", "id", id, "off", part.length()), null);
            return;
        }
        if (offer == null || !id.equals(offer.optString("id")) || f.data == null) return;
        if (f.h.optLong("off") != part.length()) throw new IOException("app part out of order");
        try (FileOutputStream o = new FileOutputStream(part, true)) { o.write(f.data); }
        if (part.length() < offer.optLong("length"))
            link.send(Frame.obj("t", "got", "id", id, "off", part.length()), null);
        else received();
    }

    private void received() {
        JSONObject what = offer;
        File apk = new File(dir, "installing-" + part.getName());
        boolean ok = part.renameTo(apk);
        offer = null;
        link.send(Frame.obj("t", "done", "id", what.optString("id")), null);
        new Thread(() -> {
            boolean self = "apk".equals(what.optString("kind"));
            String id = what.optString("id"), label = self ? "Ferry" : what.optString("label");
            link.stayAwake(60000);
            if (ok) install(c, self ? c.getPackageName() : what.optString("package"), id, label, apk);
            else report(id, label, "failed", "no space on the phone");
        }, "install").start();
    }

    private static void report(String id, String label, String state, String msg) {
        LinkService s = LinkService.instance;
        Log.i(LinkService.TAG, "install " + label + ": " + state + " " + msg);
        if (s != null) s.send(Frame.obj("t", "install", "id", id, "label", label, "state", state, "msg", msg), null);
    }

    /** Result says how it went. Deletes the APK. */
    static void install(Context c, String pkg, String id, String label, File apk) {
        try {
            PackageInstaller pi = c.getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            p.setAppPackageName(pkg);
            p.setSize(apk.length());
            if (Build.VERSION.SDK_INT >= 31) p.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            int sid = pi.createSession(p);
            try (PackageInstaller.Session s = pi.openSession(sid)) {
                try (OutputStream o = s.openWrite("app", 0, apk.length())) {
                    Files.copy(apk.toPath(), o);
                    s.fsync(o);
                }
                s.commit(PendingIntent.getBroadcast(c, sid, new Intent(c, Result.class).putExtra("id", id).putExtra("label", label),
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE).getIntentSender());
            }
        } catch (IOException | RuntimeException e) {
            Updates.finished(id, String.valueOf(e.getMessage()));
            report(id, label, "failed", String.valueOf(e.getMessage()));
        } finally {
            apk.delete();
        }
    }

    /** What Android made of the install. */
    public static class Result extends BroadcastReceiver {
        @Override public void onReceive(Context c, Intent i) {
            String id = i.getStringExtra("id"), label = i.getStringExtra("label");
            int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            NotificationManager nm = c.getSystemService(NotificationManager.class);
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm = i.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
                nm.createNotificationChannel(new NotificationChannel("update", "App installs", NotificationManager.IMPORTANCE_HIGH));
                nm.notify(label, 2, new Notification.Builder(c, "update").setSmallIcon(R.drawable.ic_ferry_mono)
                        .setContentTitle("Install " + label).setAutoCancel(true)
                        .setContentIntent(PendingIntent.getActivity(c, i.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, 0), confirm,
                                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)).build());
                Updates.finished(id, null);
                if (MainActivity.inFront) {
                    try {
                        c.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                    } catch (RuntimeException e) {      // the notification is still there
                        Log.w(LinkService.TAG, "install prompt: " + e);
                    }
                }
                report(id, label, "tap", "");
                return;
            }
            nm.cancel(label, 2);
            String msg = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            Updates.finished(id, status == PackageInstaller.STATUS_SUCCESS || status == PackageInstaller.STATUS_FAILURE_ABORTED
                    ? null : String.valueOf(msg));
            report(id, label, status == PackageInstaller.STATUS_SUCCESS ? "ok" : "failed",
                    status == PackageInstaller.STATUS_SUCCESS ? ""
                    : status == PackageInstaller.STATUS_FAILURE_ABORTED ? "cancelled on the phone" : String.valueOf(msg));
        }
    }
}
