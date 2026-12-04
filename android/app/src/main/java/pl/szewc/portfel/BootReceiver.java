package pl.szewc.portfel;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Po restarcie telefonu przywraca przypomnienia. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent in) {
        Alerts.channel(c);
        Alerts.reschedule(c);
    }
}
