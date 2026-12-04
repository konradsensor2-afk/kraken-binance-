package pl.szewc.portfel;

import android.app.AlarmManager;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

/** Planuje powiadomienia (wyplata, oplaty, zadania) wyliczone przez aplikacje. */
public final class Alerts {
    static final int MAX = 100;
    static final String CH = "alerty";

    static void channel(Context c) {
        NotificationChannel ch = new NotificationChannel(CH, "Przypomnienia", NotificationManager.IMPORTANCE_HIGH);
        ch.setDescription("Wypłata, opłaty do zapłaty, zadania");
        ((NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE)).createNotificationChannel(ch);
    }

    static PendingIntent pi(Context c, int i, String title, String text) {
        Intent in = new Intent(c, AlertReceiver.class);
        in.putExtra("id", i);
        if (title != null) { in.putExtra("title", title); in.putExtra("text", text); }
        return PendingIntent.getBroadcast(c, 1000 + i, in, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static void schedule(Context c, String json) {
        SharedPreferences sp = c.getSharedPreferences("alerty", Context.MODE_PRIVATE);
        sp.edit().putString("json", json).apply();
        AlarmManager am = (AlarmManager) c.getSystemService(Context.ALARM_SERVICE);
        for (int i = 0; i < MAX; i++) am.cancel(pi(c, i, null, null));
        try {
            JSONArray a = new JSONArray(json);
            long now = System.currentTimeMillis();
            boolean exact = Build.VERSION.SDK_INT < 31 || am.canScheduleExactAlarms();
            for (int i = 0; i < a.length() && i < MAX; i++) {
                JSONObject o = a.getJSONObject(i);
                long t = o.getLong("t");
                if (t <= now) continue;
                PendingIntent p = pi(c, i, o.optString("title"), o.optString("text"));
                if (exact) am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, t, p);
                else am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, t, p);
            }
        } catch (Exception ignored) { }
    }

    static void reschedule(Context c) {
        String j = c.getSharedPreferences("alerty", Context.MODE_PRIVATE).getString("json", "[]");
        schedule(c, j);
    }
}
