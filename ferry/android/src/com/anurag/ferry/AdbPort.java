package com.anurag.ferry;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import java.net.NetworkInterface;
import java.util.concurrent.atomic.AtomicBoolean;

/** Turns Wireless debugging on (Android turns it off whenever Wi-Fi drops) and finds its port,
 *  which changes every time, from the phone's own mDNS announcement. */
final class AdbPort {
    interface Callback { void done(int port, String err); }

    private static final String TYPE = "_adb-tls-connect._tcp";

    static void open(Context c, Callback cb) {
        try {
            Settings.Global.putInt(c.getContentResolver(), "adb_wifi_enabled", 1);
        } catch (RuntimeException e) {
            cb.done(0, "could not turn on Wireless debugging: " + e.getMessage());
            return;
        }
        NsdManager nsd = c.getSystemService(NsdManager.class);
        AtomicBoolean finished = new AtomicBoolean();
        Handler main = new Handler(Looper.getMainLooper());
        NsdManager.DiscoveryListener l = new NsdManager.DiscoveryListener() {
            private void finish(int port, String err) {
                if (!finished.compareAndSet(false, true)) return;
                try { nsd.stopServiceDiscovery(this); } catch (RuntimeException ignored) { }
                cb.done(port, err);
            }

            @Override public void onDiscoveryStarted(String t) {
                main.postDelayed(() -> finish(0, Settings.Global.getInt(c.getContentResolver(), "adb_wifi_enabled", 0) == 1
                        ? "Wireless debugging is on but its port was not announced"
                        : "Android turned Wireless debugging off again (it needs Wi-Fi on a network you allowed)"), 12000);
            }

            @Override public void onServiceFound(NsdServiceInfo s) {
                nsd.resolveService(s, new NsdManager.ResolveListener() {
                    @Override public void onResolveFailed(NsdServiceInfo i, int code) { }
                    @Override public void onServiceResolved(NsdServiceInfo i) {
                        try {   // other phones on this Wi-Fi may announce theirs too
                            if (NetworkInterface.getByInetAddress(i.getHost()) != null) finish(i.getPort(), null);
                        } catch (java.net.SocketException | RuntimeException ignored) { }
                    }
                });
            }

            @Override public void onStartDiscoveryFailed(String t, int code) { finish(0, "mDNS search failed (" + code + ")"); }
            @Override public void onStopDiscoveryFailed(String t, int code) { }
            @Override public void onServiceLost(NsdServiceInfo s) { }
            @Override public void onDiscoveryStopped(String t) { }
        };
        nsd.discoverServices(TYPE, NsdManager.PROTOCOL_DNS_SD, l);
    }
}
