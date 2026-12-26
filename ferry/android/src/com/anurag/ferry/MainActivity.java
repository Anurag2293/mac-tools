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
import android.text.TextUtils;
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
import java.util.Iterator;
import java.util.function.BooleanSupplier;
import org.json.JSONObject;

/** The features and whether each is on, and the apps Ferry keeps up to date.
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
    static volatile boolean inFront;
    private float dp;
    private View dot;
    private TextView state;
    private LinearLayout list, apps;
    private View appsSection;
    private TextView checkNow;
    private String shown = "";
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
        col.addView(appsSection = appsSection());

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
        divider(list);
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

    private void divider(LinearLayout card) {
        if (card.getChildCount() == 0) return;
        View line = new View(this);
        line.setBackgroundColor(STROKE);
        card.addView(line, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(1)));
    }

    private View appsSection() {
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setPadding(px(4), px(20), px(4), 0);
        TextView title = text("App updates", 15, MUTED);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        head.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        checkNow = text("Check now", 14, ACCENT);
        checkNow.setPadding(px(12), px(14), px(12), px(14));
        checkNow.setOnClickListener(v -> {
            LinkService s = LinkService.instance;
            if (s != null && !Updates.checking) s.updates.checkSoon();
        });
        head.addView(checkNow);
        col.addView(head);
        apps = new LinearLayout(this);
        apps.setOrientation(LinearLayout.VERTICAL);
        apps.setBackground(box(CARD, 20, STROKE));
        apps.setPadding(px(20), px(6), px(16), px(6));
        col.addView(apps);
        return col;
    }

    /** Rebuilds the rows only when something changed; runs every second. */
    private void refreshApps() {
        LinkService s = LinkService.instance;
        JSONObject states = s == null || !Prefs.on(this, Prefs.APPS) ? new JSONObject() : s.updates.states();
        appsSection.setVisibility(states.length() > 0 ? View.VISIBLE : View.GONE);
        checkNow.setText(Updates.checking ? "Checking…" : "Check now");
        checkNow.setTextColor(Updates.checking ? MUTED : ACCENT);
        String now = states + "|" + Updates.working + "|" + Updates.failed;
        if (now.equals(shown)) return;
        shown = now;
        apps.removeAllViews();
        for (Iterator<String> i = states.keys(); i.hasNext(); ) {
            String p = i.next();
            appRow(p, states.optJSONObject(p));
        }
    }

    /** One app: icon, name and version; a button when there is something to install. */
    private void appRow(String p, JSONObject st) {
        divider(apps);
        boolean installed = st.has("installed");
        boolean newer = installed && st.optLong("version") > st.optLong("installed");
        boolean working = Updates.working.contains(p);
        String version = st.optString("installedName");
        String problem = Updates.failed.getOrDefault(p, st.optString("note"));

        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setMinimumHeight(px(64));
        ImageView icon = new ImageView(this);
        try {
            icon.setImageDrawable(getPackageManager().getApplicationIcon(p));
        } catch (PackageManager.NameNotFoundException e) {
            icon.setImageDrawable(getPackageManager().getDefaultActivityIcon());
        }
        row.addView(icon, new LinearLayout.LayoutParams(px(36), px(36)));

        LinearLayout names = new LinearLayout(this);
        names.setOrientation(LinearLayout.VERTICAL);
        names.setPadding(px(14), px(8), px(8), px(8));
        names.addView(text(st.optString("label"), 18, TEXT));
        String detail = !problem.isEmpty() ? problem : newer ? version + " → " + st.optString("name") : installed ? "" : "Not installed";
        if (!detail.isEmpty()) {
            TextView d = text(detail, 13, problem.isEmpty() ? MUTED : WARN);
            d.setMaxLines(2);
            d.setEllipsize(TextUtils.TruncateAt.END);
            names.addView(d);
        }
        row.addView(names, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));

        boolean button = !working && (newer || !installed);
        TextView right = text(working ? "Installing…" : newer ? "Update" : installed ? version : "Install", 14, button ? ACCENT : MUTED);
        right.setPadding(px(12), px(12), px(4), px(12));
        if (button) {
            right.setTypeface(Typeface.DEFAULT_BOLD);
            right.setContentDescription(right.getText() + " " + st.optString("label"));
            right.setOnClickListener(v -> {
                LinkService s = LinkService.instance;
                if (s != null) s.updates.update(p);
                refreshApps();
            });
        }
        row.addView(right);
        apps.addView(row);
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
        refreshApps();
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
        inFront = true;
        LinkService.onUiVisible();
        h.post(tick);
    }

    @Override protected void onPause() {
        super.onPause();
        inFront = false;
        h.removeCallbacks(tick);
    }
}
