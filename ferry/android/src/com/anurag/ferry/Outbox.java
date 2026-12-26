package com.anurag.ferry;

import android.Manifest;
import android.content.ContentUris;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.ContentObserver;
import android.database.Cursor;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.util.Log;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.json.JSONException;
import org.json.JSONObject;

/** Sends new screenshots and shared files to the Mac, one at a time. Whatever has not arrived yet
 *  waits here, across disconnects and restarts, and continues from where it stopped. */
final class Outbox {
    private static final int PART = 256 << 10, WINDOW = 4 * PART;
    private static final long REPLY_TIMEOUT = 60000;
    private static final long SCREENSHOT_DAYS = 90;

    private static final class Item {
        String id, kind, name;
        long size, mtime;
        Uri uri;        // screenshots are read from the gallery
        File file;      // shared files from our own copy
        String key;     // screenshots: what we remember once it has arrived
    }

    private final Context c;
    private final RelayLink link;
    private final File dir;
    private final SharedPreferences sent;
    private final Object lock = new Object();
    private final Set<String> refused = new HashSet<>();
    private volatile boolean running = true;
    private boolean dirty = true;
    private int generation;          // changes whenever the session does
    private JSONObject reply;
    private volatile int waiting;
    private ContentObserver observer;

    Outbox(Context c, RelayLink link) {
        this.c = c;
        this.link = link;
        dir = new File(c.getFilesDir(), "outbox");
        dir.mkdirs();
        sent = c.getSharedPreferences("sent_screenshots", Context.MODE_PRIVATE);
    }

    static boolean canReadScreenshots(Context c) {
        return c.checkSelfPermission(Manifest.permission.READ_MEDIA_IMAGES) == PackageManager.PERMISSION_GRANTED;
    }

    int waiting() { return waiting; }

    void start() {
        observer = new ContentObserver(new Handler(Looper.getMainLooper())) {
            @Override public void onChange(boolean self) { poke(); }
        };
        c.getContentResolver().registerContentObserver(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, true, observer);
        new Thread(this::run, "outbox").start();
    }

    void stop() {
        running = false;
        c.getContentResolver().unregisterContentObserver(observer);
        poke();
    }

    /** Something new may be waiting. */
    void poke() {
        link.stayAwake(15000);
        synchronized (lock) {
            dirty = true;
            lock.notifyAll();
        }
    }

    void onConnected() { poke(); }

    void onDisconnected() {
        synchronized (lock) {
            generation++;
            reply = null;
            lock.notifyAll();
        }
    }

    void onReply(JSONObject h) {
        synchronized (lock) {
            reply = h;
            lock.notifyAll();
        }
    }

    /** Copies a shared file in; returns false if it could not be read. */
    boolean add(String name, InputStream in) {
        String id = System.currentTimeMillis() + "-" + UUID.randomUUID();
        File data = new File(dir, id + ".data"), meta = new File(dir, id + ".json"), tmp = new File(dir, id + ".tmp");
        try {
            Files.copy(in, data.toPath());
            try (FileOutputStream o = new FileOutputStream(tmp)) {
                o.write(Frame.obj("name", name, "mtime", System.currentTimeMillis()).toString().getBytes(StandardCharsets.UTF_8));
                o.getFD().sync();
            }
            if (!tmp.renameTo(meta)) throw new IOException("rename failed");
            poke();
            return true;
        } catch (IOException | RuntimeException e) {
            Log.w(LinkService.TAG, "could not queue " + name + ": " + e);
            data.delete();
            tmp.delete();
            return false;
        }
    }

    private void run() {
        while (running) {
            try {
                synchronized (lock) {
                    while (running && !dirty) lock.wait();
                    dirty = false;
                }
                List<Item> items = pending();
                waiting = items.size();
                boolean retry = false;
                for (Item it : items) {
                    if (!running || !link.isReady()) break;
                    link.send(Frame.obj("t", "queue", "n", waiting), null);
                    link.stayAwake(REPLY_TIMEOUT);
                    if (send(it)) waiting--;
                    else retry = true;
                }
                if (link.isReady()) link.send(Frame.obj("t", "queue", "n", waiting), null);
                if (retry && link.isReady()) {
                    Thread.sleep(5000);
                    synchronized (lock) { dirty = true; }
                }
            } catch (InterruptedException e) {
                return;
            } catch (RuntimeException e) {
                Log.w(LinkService.TAG, "outbox: " + e);
            }
        }
    }

    private List<Item> pending() {
        List<Item> out = new ArrayList<>();
        screenshots(out);
        File[] metas = dir.listFiles((d, n) -> n.endsWith(".json"));
        if (metas == null) return out;
        Arrays.sort(metas);
        for (File m : metas) {
            try {
                JSONObject h = new JSONObject(new String(Files.readAllBytes(m.toPath()), StandardCharsets.UTF_8));
                Item it = new Item();
                it.id = m.getName().replace(".json", "");
                it.kind = "file";
                it.name = h.getString("name");
                it.mtime = h.optLong("mtime");
                it.file = new File(dir, it.id + ".data");
                it.size = it.file.length();
                if (!refused.contains(it.id)) out.add(it);
            } catch (IOException | JSONException e) {
                Log.w(LinkService.TAG, "outbox: skipping " + m.getName() + ": " + e);
            }
        }
        return out;
    }

    private void screenshots(List<Item> out) {
        if (!canReadScreenshots(c)) return;
        String[] cols = {MediaStore.Images.Media._ID, MediaStore.Images.Media.DISPLAY_NAME, MediaStore.Images.Media.SIZE,
                MediaStore.Images.Media.DATE_ADDED, MediaStore.Images.Media.DATE_MODIFIED};
        long since = System.currentTimeMillis() / 1000 - SCREENSHOT_DAYS * 86400;
        Set<String> still = new HashSet<>();
        try (Cursor q = c.getContentResolver().query(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, cols,
                MediaStore.Images.Media.RELATIVE_PATH + " LIKE '%/Screenshots/%' AND " + MediaStore.Images.Media.DATE_ADDED + " > ?",
                new String[]{String.valueOf(since)}, MediaStore.Images.Media.DATE_ADDED)) {
            if (q == null) return;
            while (q.moveToNext()) {
                Item it = new Item();
                it.kind = "screenshot";
                it.name = q.getString(1);
                it.size = q.getLong(2);
                it.mtime = q.getLong(4) * 1000;
                it.key = it.name + "|" + q.getLong(3);
                it.id = "shot|" + it.key + "|" + it.size;
                it.uri = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, q.getLong(0));
                still.add(it.key);
                if (it.name != null && it.size > 0 && !sent.contains(it.key) && !refused.contains(it.id)) out.add(it);
            }
        } catch (RuntimeException e) {
            Log.w(LinkService.TAG, "could not list screenshots: " + e);
            return;
        }
        SharedPreferences.Editor e = sent.edit();
        if (!Prefs.on(c, Prefs.SCREENSHOTS)) {   // taken while off: never sent, not even later
            for (Item it : out) e.putBoolean(it.key, true);
            out.clear();
        }
        for (String k : sent.getAll().keySet()) if (!still.contains(k)) e.remove(k);
        e.apply();
    }

    /** True once the Mac has the whole file (or will never take it). */
    private boolean send(Item it) throws InterruptedException {
        int gen;
        synchronized (lock) {
            gen = generation;
            reply = null;
        }
        try (InputStream in = it.uri != null ? c.getContentResolver().openInputStream(it.uri) : new FileInputStream(it.file)) {
            if (in == null) return false;
            if (!link.send(Frame.obj("t", "offer", "id", it.id, "kind", it.kind, "name", it.name, "length", it.size,
                    "mtime", it.mtime), null)) return false;
            long off = -1;
            while (true) {
                JSONObject r = await(it, gen, off);
                if (r == null) return false;
                String t = r.optString("t");
                if (t.equals("done") || t.equals("refuse")) {
                    finished(it, t.equals("done"));
                    return true;
                }
                if (off < 0) {
                    off = r.optLong("off");
                    for (long left = off; left > 0; ) {
                        long n = in.skip(left);
                        if (n <= 0) throw new IOException("file got shorter");
                        left -= n;
                    }
                }
                byte[] part = new byte[(int) Math.min(PART, it.size - off)];
                for (int n = 0; n < part.length; ) {
                    int k = in.read(part, n, part.length - n);
                    if (k < 0) throw new IOException("file got shorter");
                    n += k;
                }
                link.stayAwake(REPLY_TIMEOUT);
                if (!link.send(Frame.obj("t", "part", "id", it.id, "off", off), part)) return false;
                off += part.length;
            }
        } catch (IOException | RuntimeException e) {
            Log.w(LinkService.TAG, "could not send " + it.name + ": " + e);
            return false;
        }
    }

    /** Waits until the Mac's latest answer lets us go on; null if the session ended or went silent. */
    private JSONObject await(Item it, int gen, long off) throws InterruptedException {
        long end = System.nanoTime() + REPLY_TIMEOUT * 1000000;
        synchronized (lock) {
            while (true) {
                if (gen != generation || !running) return null;
                if (reply != null && it.id.equals(reply.optString("id"))) {
                    String t = reply.optString("t");
                    if (t.equals("done") || t.equals("refuse") || off < 0
                            || (off < it.size && off - reply.optLong("off") < WINDOW)) return reply;
                }
                long ms = (end - System.nanoTime()) / 1000000;
                if (ms <= 0) return null;
                lock.wait(ms);
            }
        }
    }

    private void finished(Item it, boolean arrived) {
        if (!arrived) {
            refused.add(it.id);
            return;
        }
        Log.i(LinkService.TAG, "sent " + it.kind + " " + it.name);
        if (it.uri != null) {
            sent.edit().putBoolean(it.key, true).apply();
        } else {
            new File(dir, it.id + ".json").delete();
            it.file.delete();
        }
    }
}
