package com.anurag.ferry;

import android.content.Context;
import android.content.SharedPreferences;

final class Prefs {
    // Features, each with its own switch
    static final String CLIPBOARD = "auto_clip", SCREENSHOTS = "screenshots", FILES = "files", LIVE = "live", APPS = "apps";

    static SharedPreferences get(Context c) {
        return c.getSharedPreferences("link", Context.MODE_PRIVATE);
    }
    static String relay(Context c) { return get(c).getString("relay", ""); }
    static String token(Context c) { return get(c).getString("token", ""); }
    static boolean on(Context c, String feature) { return get(c).getBoolean(feature, true); }
    static void set(Context c, String feature, boolean on) { get(c).edit().putBoolean(feature, on).apply(); }
}
