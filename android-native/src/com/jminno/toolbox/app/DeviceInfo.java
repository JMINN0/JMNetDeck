package com.jminno.toolbox.app;

import android.app.ActivityManager;
import android.content.Context;
import android.os.Build;
import android.os.StatFs;
import android.util.DisplayMetrics;

import java.io.File;

/** 手机本机配置摘要，用来替代电脑端的硬件信息卡片。 */
public class DeviceInfo {
    public static String text(Context ctx) {
        StringBuilder sb = new StringBuilder();
        try {
            sb.append("厂商: ").append(Build.MANUFACTURER).append("\n");
            sb.append("型号: ").append(Build.MODEL).append("\n");
            sb.append("Android: ").append(Build.VERSION.RELEASE)
                    .append("（API ").append(Build.VERSION.SDK_INT).append("）\n");
            sb.append("CPU: ").append(Build.SUPPORTED_ABIS.length > 0 ? Build.SUPPORTED_ABIS[0] : Build.CPU_ABI).append("\n");
            DisplayMetrics dm = ctx.getResources().getDisplayMetrics();
            sb.append("屏幕: ").append(dm.widthPixels).append(" × ").append(dm.heightPixels)
                    .append(" @ ").append(Math.round(dm.density)).append("dpi\n");
            ActivityManager am = (ActivityManager) ctx.getSystemService(Context.ACTIVITY_SERVICE);
            if (am != null) {
                ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
                am.getMemoryInfo(mi);
                sb.append("内存: 可用 ").append(mi.availMem / 1024 / 1024).append(" MB");
                if (mi.totalMem > 0) sb.append(" / 共 ").append(mi.totalMem / 1024 / 1024).append(" MB");
                sb.append("\n");
            }
            StatFs st = new StatFs(ctx.getFilesDir().getAbsolutePath());
            long total = st.getBlockCountLong() * st.getBlockSizeLong();
            long free = st.getAvailableBlocksLong() * st.getBlockSizeLong();
            sb.append("存储: 可用 ").append(free / 1024 / 1024 / 1024).append(" GB");
            if (total > 0) sb.append(" / 共 ").append(total / 1024 / 1024 / 1024).append(" GB");
            sb.append("\n");
        } catch (Throwable t) {
            sb.append("读取失败: ").append(t.getMessage());
        }
        return sb.toString().trim();
    }
}
