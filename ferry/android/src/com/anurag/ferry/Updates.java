package com.anurag.ferry;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.PowerManager;
import android.util.Log;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Keeps the apps from `ferry apps` up to date from their GitHub releases, also while the Mac is off.
 *  The Mac sends the list and a read-only GitHub token; what was found is remembered per app. */
final class Updates {
    private static final int FLAGS = PackageManager.GET_SIGNING_CERTIFICATES;
    private final Context c;
    private final PowerManager.WakeLock awake;

    Updates(Context c) {
        this.c = c;
        awake = c.getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ferry:updates");
        awake.setReferenceCounted(false);
    }

    /** Answers the Mac: takes a new list, checks now if asked, and tells where every app stands. */
    void handle(JSONObject h, LinkService s) {
        new Thread(() -> {
            List<String> said = new ArrayList<>();
            String list = h.has("list") ? h.optJSONObject("list").toString() : null;
            boolean changed = list != null && !list.equals(Prefs.get(c).getString("updates", ""));
            if (changed) Prefs.get(c).edit().putString("updates", list).commit();
            if (h.optBoolean("check")) check(true, said);
            s.send(Frame.obj("t", "updates", "id", h.optString("id"), "said", new JSONArray(said), "apps", states()), null);
            if (changed && !h.optBoolean("check")) check(false, said);
        }, "updates").start();
    }

    void checkSoon() { new Thread(() -> check(false, new ArrayList<>()), "updates").start(); }

    private JSONObject read(String key) {
        try {
            return new JSONObject(Prefs.get(c).getString(key, "{}"));
        } catch (JSONException e) {
            return new JSONObject();
        }
    }

    private JSONObject states() {
        JSONObject apps = apps(), out = new JSONObject();
        for (Iterator<String> i = apps.keys(); i.hasNext(); ) {
            String p = i.next();
            PackageInfo now = installed(p);
            JSONObject st = read("update." + p);
            try {
                if (now != null) st.put("installed", now.getLongVersionCode()).put("installedName", now.versionName);
                out.put(p, st);
            } catch (JSONException ignored) { }
        }
        return out;
    }

    private JSONObject apps() {
        JSONObject a = read("updates").optJSONObject("apps");
        return a == null ? new JSONObject() : a;
    }

    private PackageInfo installed(String p) {
        try {
            return c.getPackageManager().getPackageInfo(p, FLAGS);
        } catch (PackageManager.NameNotFoundException e) {
            return null;
        }
    }

    /** One at a time. A version that was already handed to Android (and maybe declined) is only
     *  installed again with `force`; so is an app that is not on the phone. */
    private synchronized void check(boolean force, List<String> said) {
        if (!Prefs.on(c, Prefs.APPS)) {
            said.add("Apps is switched off in the Ferry app");
            return;
        }
        String token = read("updates").optString("token");
        JSONObject apps = apps();
        awake.acquire(10 * 60000);
        try {
            for (Iterator<String> i = apps.keys(); i.hasNext(); ) {
                String p = i.next();
                JSONObject app = apps.optJSONObject(p), st = read("update." + p);
                String label = app.optString("label", p), note = "";
                try {
                    said.add(label + ": " + check(p, label, app.optString("repo"), token, st, force));
                } catch (IOException | JSONException | RuntimeException e) {
                    note = e instanceof IOException && e.getMessage() != null ? e.getMessage() : e.toString();
                    said.add(label + ": " + note);
                    Log.w(LinkService.TAG, "update " + label + ": " + e);
                }
                try { st.put("note", note); } catch (JSONException ignored) { }
                Prefs.get(c).edit().putString("update." + p, st.toString()).commit();
            }
        } finally {
            awake.release();
        }
    }

    private String check(String p, String label, String repo, String token, JSONObject st, boolean force)
            throws IOException, JSONException {
        PackageInfo now = installed(p);
        if (now == null && !force) return "not installed";
        JSONObject asset = latest(repo, token);
        long id = asset.getLong("id");
        boolean known = st.optLong("asset") == id;
        if (known && now != null && now.getLongVersionCode() >= st.optLong("version")) return "up to date (" + now.versionName + ")";
        if (known && st.optLong("sent") == id && !force) return "offered before";

        File apk = new File(c.getCacheDir(), "update.apk");
        try {
            download("https://api.github.com/repos/" + repo + "/releases/assets/" + id, token, apk);
            if (apk.length() != asset.getLong("size")) throw new IOException("the download was cut short");
            PackageInfo next = c.getPackageManager().getPackageArchiveInfo(apk.getPath(), FLAGS);
            if (next == null) throw new IOException(asset.optString("name") + " is not an app");
            if (!p.equals(next.packageName)) throw new IOException(asset.optString("name") + " is " + next.packageName + ", not " + p);
            st.put("asset", id).put("version", next.getLongVersionCode()).put("name", next.versionName);
            if (now != null && now.getLongVersionCode() >= next.getLongVersionCode()) return "up to date (" + now.versionName + ")";
            if (now != null && !Installer.cert(now).equals(Installer.cert(next)))
                throw new IOException("the release is signed with a different key than the app on the phone");
            st.put("sent", id);
            Prefs.get(c).edit().putString("update." + p, st.toString()).commit();   // before Android may ask
            Installer.install(c, p, "update-" + p + "-" + id, label, apk);
            return "installing " + next.versionName;
        } finally {
            apk.delete();
        }
    }

    /** The APK in the newest full release that has one. */
    private JSONObject latest(String repo, String token) throws IOException, JSONException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        get("https://api.github.com/repos/" + repo + "/releases?per_page=20", token, "application/vnd.github+json", out);
        JSONArray releases = new JSONArray(new String(out.toByteArray(), StandardCharsets.UTF_8));
        for (int i = 0; i < releases.length(); i++) {
            JSONObject r = releases.getJSONObject(i);
            if (r.optBoolean("draft") || r.optBoolean("prerelease")) continue;
            JSONArray assets = r.getJSONArray("assets");
            for (String want : new String[]{"arm64", "universal", ""}) {
                for (int j = 0; j < assets.length(); j++) {
                    String name = assets.getJSONObject(j).getString("name");
                    if (name.endsWith(".apk") && name.contains(want)) return assets.getJSONObject(j);
                }
            }
        }
        throw new IOException(repo + " has no release with an APK");
    }

    private void download(String url, String token, File to) throws IOException {
        try (OutputStream o = new FileOutputStream(to)) { get(url, token, "application/octet-stream", o); }
    }

    /** GitHub answers downloads with a redirect to its file store, which must not see the token. */
    private void get(String url, String token, String accept, OutputStream out) throws IOException {
        for (int hop = 0; hop < 5; hop++) {
            HttpURLConnection h = (HttpURLConnection) new URL(url).openConnection();
            try {
                h.setInstanceFollowRedirects(false);
                h.setConnectTimeout(20000);
                h.setReadTimeout(30000);
                h.setRequestProperty("Accept", accept);
                h.setRequestProperty("User-Agent", "ferry");
                if (!token.isEmpty() && url.startsWith("https://api.github.com/")) h.setRequestProperty("Authorization", "Bearer " + token);
                int code = h.getResponseCode();
                if (code / 100 == 3) {
                    url = h.getHeaderField("Location");
                    if (url == null || !url.startsWith("https://")) throw new IOException("GitHub sent a bad redirect");
                    continue;
                }
                if (code == 401) throw new IOException("GitHub no longer accepts the token (ferry apps token)");
                if (code == 404) throw new IOException("the GitHub token cannot read this repo (ferry apps token)");
                if (code != 200) throw new IOException("GitHub answered " + code);
                try (InputStream in = h.getInputStream()) {
                    byte[] b = new byte[65536];
                    for (int n; (n = in.read(b)) > 0; ) out.write(b, 0, n);
                }
                return;
            } finally {
                h.disconnect();
            }
        }
        throw new IOException("too many redirects from GitHub");
    }
}
