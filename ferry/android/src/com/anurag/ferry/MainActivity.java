package com.anurag.ferry;

import android.Manifest;
import android.app.Activity;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import java.util.function.BooleanSupplier;

/** The features and whether each is on. Text appears only when something needs a tap.
 *  Built in code so the build needs no AndroidX or layout XML. */
public class MainActivity extends Activity {
    static final int BG = 0xFF0E1113;
    static final int CARD = 0xFF171B1F;
    static final int STROKE = 0xFF232A30;
    static final int TEXT = 0xFFEDEFF1;
    static final int MUTED = 0xFF9AA4AD;
    static final int ACCENT = 0xFFFF7A59;
    static final int GOOD = 0xFF4CC38A;
    static final int WARN = 0xFFF2A93B;

    private final Handler h = new Handler(Looper.getMainLooper());
    private float dp;
    private View dot;
    private TextView state;
    private LinearLayout list;
    private Runnable refreshRows = () -> { };

    private final Runnable tick = new Runnable() {
        @Override public void run() { refresh(); h.postDelayed(this, 1000); }
    };

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        LinkService.start(this);
        dp = getResources().getDisplayMetrics().density;
        getWindow().getDecorView().setBackgroundColor(BG);
        getWindow().setNavigationBarColor(Color.TRANSPARENT);
        getWindow().setStatusBarColor(Color.TRANSPARENT);

        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(px(20), px(12), px(20), px(28));
        col.addView(header());

        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        list.setBackground(box(CARD, 20, STROKE));
        list.setPadding(px(20), px(6), px(16), px(6));
        feature("Clipboard", Prefs.CLIPBOARD, () -> ClipWatcher.canReadLogs(this) && LinkService.autoClipReady(),
                LinkService::onUiVisible);
        feature("Screenshots", Prefs.SCREENSHOTS, () -> Outbox.canReadScreenshots(this),
                () -> requestPermissions(new String[]{Manifest.permission.READ_MEDIA_IMAGES}, 1));
        feature("Files", Prefs.FILES, () -> true, () -> { });
        feature("Live view", Prefs.LIVE, () -> ShotService.canToggle(this), () -> { });
        feature("Apps", Prefs.APPS, () -> getPackageManager().canRequestPackageInstalls(),
                () -> startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getPackageName()))));
        col.addView(list);

        ScrollView sv = new ScrollView(this);
        sv.setFillViewport(true);
        sv.addView(col);
        sv.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets s = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            v.setPadding(s.left, s.top, s.right, s.bottom);
            return WindowInsets.CONSUMED;
        });
        setContentView(sv);
    }

    private View header() {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(px(4), px(16), px(4), px(24));

        FrameLayout logo = new FrameLayout(this);
        GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.TL_BR, new int[]{0xFF101216, 0xFF2A2F38});
        bg.setCornerRadius(px(14));
        bg.setStroke(px(1), STROKE);
        logo.setBackground(bg);
        logo.setClipToOutline(true);
        ImageView glyph = new ImageView(this);
        glyph.setImageResource(R.drawable.ic_ferry_fg);
        logo.addView(glyph, new FrameLayout.LayoutParams(px(66), px(66), Gravity.CENTER));
        row.addView(logo, new LinearLayout.LayoutParams(px(48), px(48)));

        TextView name = text("Ferry", 26, TEXT);
        name.setTypeface(Typeface.DEFAULT_BOLD);
        name.setPadding(px(14), 0, 0, 0);
        row.addView(name, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));

        dot = new View(this);
        row.addView(dot, new LinearLayout.LayoutParams(px(9), px(9)));
        state = text("", 14, MUTED);
        state.setPadding(px(8), 0, 0, 0);
        row.addView(state);
        return row;
    }

    /** One row: name and switch, plus "Tap to allow" while it is on but Android blocks it. */
    private void feature(String label, String key, BooleanSupplier allowed, Runnable allow) {
        if (list.getChildCount() > 0) {
            View line = new View(this);
            line.setBackgroundColor(STROKE);
            list.addView(line, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(1)));
        }
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setMinimumHeight(px(64));
        row.addView(text(label, 18, TEXT), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView blocked = text("Tap to allow", 14, WARN);
        blocked.setPadding(px(12), px(12), px(12), px(12));
        blocked.setOnClickListener(v -> allow.run());
        row.addView(blocked);

        Switch sw = new Switch(this);
        sw.setContentDescription(label);
        sw.setChecked(Prefs.on(this, key));
        int[][] states = {{android.R.attr.state_checked}, {}};
        sw.setThumbTintList(new ColorStateList(states, new int[]{Color.WHITE, 0xFFB8C0C7}));
        sw.setTrackTintList(new ColorStateList(states, new int[]{ACCENT, 0xFF39424A}));
        sw.setTrackTintMode(android.graphics.PorterDuff.Mode.SRC_IN);
        sw.setOnCheckedChangeListener((v, on) -> {
            Prefs.set(this, key, on);
            if (key.equals(Prefs.FILES)) showInShareSheet(on);
            LinkService.featuresChanged();
            refresh();
        });
        row.addView(sw);
        row.setOnClickListener(v -> sw.toggle());
        list.addView(row);

        Runnable before = refreshRows;
        refreshRows = () -> {
            before.run();
            blocked.setVisibility(sw.isChecked() && !allowed.getAsBoolean() ? View.VISIBLE : View.GONE);
        };
    }

    private void showInShareSheet(boolean on) {
        getPackageManager().setComponentEnabledSetting(new ComponentName(this, ShareActivity.class),
                on ? PackageManager.COMPONENT_ENABLED_STATE_DEFAULT : PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                PackageManager.DONT_KILL_APP);
    }

    private void refresh() {
        boolean connected = LinkService.isConnected();
        dot.setBackground(box(connected ? GOOD : MUTED, 5, 0));
        state.setText(connected ? "Connected" : "Mac offline");
        refreshRows.run();
    }

    private GradientDrawable box(int color, int radius, int stroke) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(color);
        d.setCornerRadius(px(radius));
        if (stroke != 0) d.setStroke(px(1), stroke);
        return d;
    }

    private TextView text(String s, int sp, int color) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        return t;
    }

    private int px(float v) { return Math.round(v * dp); }

    @Override public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        LinkService.featuresChanged();
    }

    @Override protected void onResume() {
        super.onResume();
        LinkService.onUiVisible();
        h.post(tick);
    }

    @Override protected void onPause() {
        super.onPause();
        h.removeCallbacks(tick);
    }
}
