package com.jminno.toolbox.app;

import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;

/** 唤醒后尝试把用户选定的 AI App 切到前台。系统可能拦截后台启动。 */
public class WakeLauncher {
    public static boolean launch(Context ctx, String pkg) {
        if (pkg == null || pkg.isEmpty()) return false;
        try {
            PackageManager pm = ctx.getPackageManager();
            Intent i = pm.getLaunchIntentForPackage(pkg);
            if (i == null) return false;
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
            ctx.startActivity(i);
            return true;
        } catch (Throwable t) {
            return false;
        }
    }
}
