package pl.szewc.portfel;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class AlertReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent in) {
        Alerts.channel(c);
        String title = in.getStringExtra("title");
        if (title == null) return;
        PendingIntent open = PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(c, Alerts.CH)
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle(title)
                .setContentText(in.getStringExtra("text"))
                .setStyle(new Notification.BigTextStyle().bigText(in.getStringExtra("text")))
                .setContentIntent(open)
                .setAutoCancel(true)
                .build();
        ((NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE))
                .notify(2000 + in.getIntExtra("id", 0), n);
    }
}
