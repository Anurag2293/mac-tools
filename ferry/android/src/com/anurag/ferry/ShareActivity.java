package com.anurag.ferry;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.widget.Toast;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;

/** "Send to Mac" in the share sheet: text goes to the Mac clipboard, files to ~/Downloads. */
public class ShareActivity extends Activity {
    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        Intent in = getIntent();
        LinkService svc = LinkService.instance;
        Context app = getApplicationContext();
        if (svc == null) {
            LinkService.start(app);
            Toast.makeText(app, "Ferry was not running. Try again.", Toast.LENGTH_SHORT).show();
            finish();
            return;
        }
        ArrayList<Uri> uris = new ArrayList<>();
        if (Intent.ACTION_SEND_MULTIPLE.equals(in.getAction())) {
            ArrayList<Uri> l = in.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri.class);
            if (l != null) uris.addAll(l);
        } else {
            Uri u = in.getParcelableExtra(Intent.EXTRA_STREAM, Uri.class);
            if (u != null) uris.add(u);
        }
        String text = in.getStringExtra(Intent.EXTRA_TEXT);
        if (uris.isEmpty()) {
            if (text != null && !text.isEmpty()) {
                svc.sendClipText(text, true);
                Toast.makeText(app, LinkService.isConnected() ? "Copied on Mac" : "Will copy when the Mac is back", Toast.LENGTH_SHORT).show();
            }
            finish();
            return;
        }
        boolean now = LinkService.isConnected();
        // Read the streams before finishing: the URI grant lives as long as this activity.
        Handler h = new Handler(Looper.getMainLooper());
        new Thread(() -> {
            int sent = 0;
            for (Uri u : uris) {
                if (queue(svc, u)) sent++;
            }
            int n = sent;
            h.post(() -> {
                Toast.makeText(app, n == 0 ? "Could not read the shared file" :
                        (now ? "Sending " : "Will send ") + (n == 1 ? "to Mac" : n + " files to Mac") + (now ? "" : " when it is back"), Toast.LENGTH_SHORT).show();
                finish();
            });
        }, "share").start();
    }

    private String displayName(Uri u) {
        try (Cursor c = getContentResolver().query(u, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst() && !c.isNull(0)) return c.getString(0);
        } catch (RuntimeException ignored) {
        }
        String last = u.getLastPathSegment();
        return last != null ? last : "shared-file";
    }

    private boolean queue(LinkService svc, Uri uri) {
        try (InputStream in = getContentResolver().openInputStream(uri)) {
            return in != null && svc.relay.outbox.add(displayName(uri), in);
        } catch (IOException | RuntimeException e) {
            return false;
        }
    }
}
