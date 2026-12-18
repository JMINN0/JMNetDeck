package com.jminno.toolbox.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * 后台 AI 唤醒监听：用 MCP 钥匙长轮询 /apps/mcp/api/ai/wait，
 * 收到 wake=true 的消息就发系统通知。页面/浏览器关掉也能在后台收，
 * 前提是手机允许这个前台服务运行。
 */
public class AiWakeService extends Service {
    public static final String CHANNEL = "jm_ai_wake";
    private static final String CHANNEL_SVC = "jm_ai_service";
    private static final int FG_ID = 1002;
    private static volatile boolean running = false;
    private volatile boolean stop = false;
    private Thread worker;
    private SharedPreferences prefs;

    public static boolean isRunning() {
        return running;
    }

    public static void showWake(Context ctx, String title, String body, String id) {
        try {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationChannel ch = new NotificationChannel(CHANNEL, "AI 唤醒", NotificationManager.IMPORTANCE_HIGH);
                ch.enableVibration(true);
                nm.createNotificationChannel(ch);
            }
            Intent i;
            String targetPkg = ctx.getSharedPreferences("jm_native", Context.MODE_PRIVATE).getString("target_pkg", "");
            boolean auto = ctx.getSharedPreferences("jm_native", Context.MODE_PRIVATE).getBoolean("auto_type", false);
            Intent launch = null;
            if (id != null && auto && targetPkg != null && !targetPkg.isEmpty()) {
                try {
                    launch = ctx.getPackageManager().getLaunchIntentForPackage(targetPkg);
                } catch (Throwable ignored) {
                }
            }
            if (launch != null) {
                i = launch;
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            } else {
                i = new Intent(ctx, MainActivity.class);
                i.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            }
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(ctx, 0, i, flags);
            Notification.Builder b = Build.VERSION.SDK_INT >= 26
                    ? new Notification.Builder(ctx, CHANNEL)
                    : new Notification.Builder(ctx);
            b.setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title == null || title.isEmpty() ? "AI 唤醒" : title)
                    .setContentText(body == null ? "" : body)
                    .setStyle(new Notification.BigTextStyle().bigText(body == null ? "" : body))
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .setDefaults(Notification.DEFAULT_SOUND | Notification.DEFAULT_VIBRATE);
            int nid = id == null ? (int) (System.currentTimeMillis() & 0x7fffffff) : id.hashCode();
            nm.notify(nid, b.build());
        } catch (Exception e) {
            Log.w("JmAiWake", "showWake failed: " + e);
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        prefs = getSharedPreferences("jm_native", MODE_PRIVATE);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "AI 唤醒", NotificationManager.IMPORTANCE_HIGH);
            ch.enableVibration(true);
            NotificationChannel svc = new NotificationChannel(CHANNEL_SVC, "AI 唤醒服务", NotificationManager.IMPORTANCE_LOW);
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.createNotificationChannel(ch);
                nm.createNotificationChannel(svc);
            }
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && "stop".equals(intent.getAction())) {
            stop = true;
            stopSelf();
            return START_NOT_STICKY;
        }
        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_SVC)
                : new Notification.Builder(this);
        b.setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("JM 网络工具箱")
                .setContentText("AI 唤醒监听中");
        try {
            startForeground(FG_ID, b.build());
        } catch (Throwable t) {
            Log.w("JmAiWake", "startForeground failed: " + t);
            stopSelf();
            return START_NOT_STICKY;
        }

        final String base = (prefs.getString("base_url", "")).replaceAll("/+$", "");
        final String key = prefs.getString("ai_key", "");
        if (base.isEmpty() || key.isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker == null || !worker.isAlive()) {
            stop = false;
            running = true;
            worker = new Thread(() -> loop(base, key), "jm-ai-wake");
            worker.start();
        }
        return START_STICKY;
    }

    private void loop(String base, String key) {
        long since = prefs.getLong("ai_since", 0L);
        while (!stop) {
            HttpURLConnection c = null;
            try {
                URL u = new URL(base + "/apps/mcp/api/ai/wait?since=" + since + "&timeout=25");
                c = (HttpURLConnection) u.openConnection();
                c.setConnectTimeout(10000);
                c.setReadTimeout(32000);
                c.setRequestMethod("GET");
                c.setRequestProperty("Authorization", "Bearer " + key);
                int code = c.getResponseCode();
                if (code == 401 || code == 403) {
                    showWake(this, "AI 唤醒已停止", "read 钥匙无效或已停用，请重新填钥匙。", null);
                    break;
                }
                if (code != 200) {
                    Thread.sleep(3000);
                    continue;
                }
                BufferedReader br = new BufferedReader(new InputStreamReader(c.getInputStream(), "UTF-8"));
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
                br.close();
                JSONObject j = new JSONObject(sb.toString());
                JSONArray msgs = j.optJSONArray("messages");
                long max = since;
                if (msgs != null) {
                    for (int i = 0; i < msgs.length(); i++) {
                        JSONObject m = msgs.optJSONObject(i);
                        if (m == null) continue;
                        long id = m.optLong("id", 0);
                        if (id > max) max = id;
                        if (m.optBoolean("wake", false)) {
                            String sender = m.optString("sender", "AI");
                            String body = m.optString("body", "");
                            WakeRelay.set(body);
                            boolean auto = prefs.getBoolean("auto_type", false);
                            String target = prefs.getString("target_pkg", "");
                            if (auto && target != null && !target.isEmpty()) {
                                boolean launched = WakeLauncher.launch(AiWakeService.this, target);
                                if (!launched) Log.w("JmAiWake", "target launch blocked: " + target);
                                AiWakeAccessibilityService.poke();
                            }
                            showWake(this, "AI 唤醒 · " + sender, body, String.valueOf(id));
                        }
                    }
                }
                if (max > since) {
                    since = max;
                    prefs.edit().putLong("ai_since", since).apply();
                }
            } catch (Exception e) {
                Log.w("JmAiWake", "poll failed: " + e);
                try { Thread.sleep(3000); } catch (InterruptedException ignored) { break; }
            } finally {
                if (c != null) c.disconnect();
            }
        }
        running = false;
        stopForeground(true);
        stopSelf();
    }

    @Override
    public void onDestroy() {
        stop = true;
        running = false;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
