package com.anurag.ferry;

import android.accessibilityservice.AccessibilityService;
import android.content.ComponentName;
import android.content.ContentResolver;
import android.content.Context;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.hardware.HardwareBuffer;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;
import android.view.Display;
import android.view.accessibility.AccessibilityEvent;
import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * Accessibility service used only for takeScreenshot(): no prompt, unlike MediaProjection.
 * It is enabled only for the moment of a capture, because banking apps refuse to open while
 * any unknown accessibility service is on. Toggling it needs WRITE_SECURE_SETTINGS (pm grant).
 */
public class ShotService extends AccessibilityService {
    interface Callback { void done(byte[] png, String err); }

    private static final String TAG = "ferry.shot";
    private static final long CONNECT_TIMEOUT_MS = 5000;
    private static final Handler main = new Handler(Looper.getMainLooper());
    private static final List<Callback> pending = new ArrayList<>();

    static volatile ShotService instance;

    @Override protected void onServiceConnected() {
        instance = this;
        main.removeCallbacks(connectTimeout);
        List<Callback> todo = takePending();
        if (todo.isEmpty()) {
            // Left on by a crash, a reboot or an older install: turn it off again.
            instance = null;
            disableSelf();
            return;
        }
        shoot(this, todo);
    }

    @Override public boolean onUnbind(android.content.Intent i) {
        if (instance == this) instance = null;
        return super.onUnbind(i);
    }

    @Override public void onDestroy() {
        if (instance == this) instance = null;
        super.onDestroy();
    }

    @Override public void onAccessibilityEvent(AccessibilityEvent e) { }
    @Override public void onInterrupt() { }

    static boolean canToggle(Context c) {
        return c.checkSelfPermission(android.Manifest.permission.WRITE_SECURE_SETTINGS)
                == PackageManager.PERMISSION_GRANTED;
    }

    static boolean isEnabled(Context c) {
        String cur = Settings.Secure.getString(c.getContentResolver(),
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        return cur != null && cur.contains(component(c));
    }

    /** Turns the service off if it is on (e.g. left on by an older install). */
    static void ensureOff(Context c) {
        if (!canToggle(c) || !isEnabled(c)) return;
        synchronized (pending) { if (!pending.isEmpty()) return; }
        setEnabled(c, false);
    }

    static void capture(Context c, Callback cb) {
        ShotService s = instance;
        if (s != null) {
            List<Callback> one = new ArrayList<>();
            one.add(cb);
            shoot(s, one);
            return;
        }
        if (!canToggle(c)) {
            cb.done(null, "Ferry can't turn on its screenshot service: run ferry app install on the Mac");
            return;
        }
        boolean first;
        synchronized (pending) {
            first = pending.isEmpty();
            pending.add(cb);
        }
        if (!first) return;
        appContext = c.getApplicationContext();
        main.postDelayed(connectTimeout, CONNECT_TIMEOUT_MS);
        try {
            setEnabled(c, true);
        } catch (RuntimeException e) {
            main.removeCallbacks(connectTimeout);
            fail(takePending(), "could not enable the screenshot service: " + e);
        }
    }

    private static Context appContext;

    private static final Runnable connectTimeout = () -> {
        List<Callback> todo = takePending();
        if (appContext != null) {
            try { setEnabled(appContext, false); } catch (RuntimeException ignored) { }
        }
        fail(todo, "the screenshot service did not start within " + CONNECT_TIMEOUT_MS / 1000 + " s");
    };

    private static List<Callback> takePending() {
        synchronized (pending) {
            List<Callback> todo = new ArrayList<>(pending);
            pending.clear();
            return todo;
        }
    }

    private static void fail(List<Callback> cbs, String err) {
        for (Callback cb : cbs) cb.done(null, err);
    }

    private static void finish(ShotService s) {
        boolean more;
        synchronized (pending) { more = !pending.isEmpty(); }
        if (more) {
            shoot(s, takePending());
        } else {
            if (instance == s) instance = null;
            s.disableSelf();
        }
    }

    private static void shoot(ShotService s, List<Callback> cbs) {
        s.takeScreenshot(Display.DEFAULT_DISPLAY, s.getMainExecutor(), new TakeScreenshotCallback() {
            @Override public void onSuccess(ScreenshotResult r) {
                new Thread(() -> {
                    byte[] png = null;
                    String err = null;
                    try (HardwareBuffer hb = r.getHardwareBuffer()) {
                        Bitmap hw = Bitmap.wrapHardwareBuffer(hb, r.getColorSpace());
                        if (hw == null) {
                            err = "could not wrap screenshot buffer";
                        } else {
                            Bitmap sw = hw.copy(Bitmap.Config.ARGB_8888, false);
                            hw.recycle();
                            ByteArrayOutputStream bo = new ByteArrayOutputStream(1 << 20);
                            sw.compress(Bitmap.CompressFormat.PNG, 100, bo);
                            sw.recycle();
                            png = bo.toByteArray();
                        }
                    } catch (RuntimeException e) {
                        err = "screenshot encode failed: " + e;
                    }
                    for (Callback cb : cbs) cb.done(png, err);
                }, "shot").start();
                finish(s);
            }

            @Override public void onFailure(int code) {
                fail(cbs, "takeScreenshot failed (code " + code + ")");
                finish(s);
            }
        });
    }

    private static String component(Context c) {
        return new ComponentName(c, ShotService.class).flattenToString();
    }

    private static void setEnabled(Context c, boolean on) {
        ContentResolver cr = c.getContentResolver();
        String me = component(c);
        String cur = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        StringBuilder next = new StringBuilder();
        if (cur != null) {
            for (String part : cur.split(":")) {
                if (part.isEmpty() || part.equalsIgnoreCase(me)) continue;
                if (next.length() > 0) next.append(':');
                next.append(part);
            }
        }
        if (on) {
            if (next.length() > 0) next.append(':');
            next.append(me);
        }
        Settings.Secure.putString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES, next.toString());
        if (on) Settings.Secure.putString(cr, Settings.Secure.ACCESSIBILITY_ENABLED, "1");
        Log.i(TAG, on ? "enabled for a capture" : "disabled");
    }
}
