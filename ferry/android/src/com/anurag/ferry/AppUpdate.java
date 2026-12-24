package com.anurag.ferry;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.Files;
import org.json.JSONObject;

/** Installs new versions of this app that the Mac sends (`ferry app update`). Android itself
 *  refuses an APK that is not signed with the same key. */
final class AppUpdate {
    private static final long MAX_APK = 64 << 20;
    private final Context c;
    private final RelayLink link;
    private JSONObject offer;
    private File part;

    AppUpdate(Context c, RelayLink link) { this.c = c; this.link = link; }

    static long version(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode();
        } catch (PackageManager.NameNotFoundException e) {
            return 0;
        }
    }

    void handle(Frame f) throws IOException {
        String id = f.h.optString("id");
        if (f.type().equals("offer")) {
            offer = null;
            long size = f.h.optLong("length");
            if (!"apk".equals(f.h.optString("kind")) || size <= 0 || size > MAX_APK) {
                link.send(Frame.obj("t", "refuse", "id", id), null);
                return;
            }
            offer = f.h;
            part = new File(c.getCacheDir(), "update.apk");
            part.delete();
            link.send(Frame.obj("t", "want", "id", id, "off", 0), null);
            return;
        }
        if (offer == null || !id.equals(offer.optString("id")) || f.data == null) return;
        if (f.h.optLong("off") != part.length()) throw new IOException("update part out of order");
        try (FileOutputStream o = new FileOutputStream(part, true)) { o.write(f.data); }
        if (part.length() < offer.optLong("length")) {
            link.send(Frame.obj("t", "got", "id", id, "off", part.length()), null);
            return;
        }
        offer = null;
        link.send(Frame.obj("t", "done", "id", id), null);
        new Thread(this::install, "install").start();
    }

    private void install() {
        link.stayAwake(60000);
        try {
            PackageInstaller pi = c.getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            p.setAppPackageName(c.getPackageName());
            if (Build.VERSION.SDK_INT >= 31) p.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            int id = pi.createSession(p);
            try (PackageInstaller.Session s = pi.openSession(id)) {
                try (OutputStream o = s.openWrite("ferry", 0, part.length())) {
                    Files.copy(part.toPath(), o);
                    s.fsync(o);
                }
                s.commit(PendingIntent.getBroadcast(c, id, new Intent(c, Result.class),
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE).getIntentSender());
            }
        } catch (IOException | RuntimeException e) {
            Log.w(LinkService.TAG, "update failed: " + e);
            link.send(Frame.obj("t", "log", "msg", "app update failed: " + e), null);
        }
    }

    /** What Android made of the install. Success normally kills this process first. */
    public static class Result extends BroadcastReceiver {
        @Override public void onReceive(Context c, Intent i) {
            int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            String msg = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            LinkService s = LinkService.instance;
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm = i.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
                NotificationManager nm = c.getSystemService(NotificationManager.class);
                nm.createNotificationChannel(new NotificationChannel("update", "Ferry updates", NotificationManager.IMPORTANCE_HIGH));
                nm.notify(2, new Notification.Builder(c, "update").setSmallIcon(R.drawable.ic_ferry_mono)
                        .setContentTitle("Ferry update ready").setContentText("Tap to install").setAutoCancel(true)
                        .setContentIntent(PendingIntent.getActivity(c, 2, confirm,
                                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)).build());
                msg = "waiting for you to tap the notification on the phone";
            }
            Log.i(LinkService.TAG, "update status " + status + ": " + msg);
            if (s != null && status != PackageInstaller.STATUS_SUCCESS)
                s.send(Frame.obj("t", "log", "msg", "app update: " + msg), null);
        }
    }
}
