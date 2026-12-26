package com.anurag.ferry;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;

/** Set by `ferry app install` over adb; protected so only the shell user can send it. */
public class ConfigReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        SharedPreferences.Editor e = Prefs.get(c).edit();
        if (i.hasExtra("relay")) e.putString("relay", i.getStringExtra("relay"));
        if (i.hasExtra("token")) e.putString("token", i.getStringExtra("token"));
        e.commit();
        LinkService.start(c);
        try {
            c.startService(new Intent(c, LinkService.class).setAction(LinkService.ACTION_RECONNECT));
        } catch (RuntimeException ignored) {
        }
        setResultCode(1);
        setResultData("configured relay=" + Prefs.relay(c));
    }
}
