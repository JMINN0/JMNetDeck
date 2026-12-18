package com.jminno.toolbox.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

/** JM 网络工具箱原生版：本机诊断 + 本地 MCP + AI 唤醒。 */
public class MainActivity extends Activity {
    private SharedPreferences prefs;
    private TextView status;
    private TextView netText;
    private TextView mcpStatus;
    private TextView wakeStatus;
    private final Handler ui = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("jm_native", MODE_PRIVATE);

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xff0b0e11);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(14), dp(12), dp(14), dp(20));
        scroll.addView(root);

        LinearLayout brandRow = new LinearLayout(this);
        brandRow.setOrientation(LinearLayout.HORIZONTAL);
        brandRow.setGravity(Gravity.CENTER_VERTICAL);
        ImageView logo = new ImageView(this);
        int iconId = getResources().getIdentifier("ic_launcher", "mipmap", getPackageName());
        if (iconId != 0) logo.setImageResource(iconId);
        brandRow.addView(logo, new LinearLayout.LayoutParams(dp(38), dp(38)));
        LinearLayout titleBox = new LinearLayout(this);
        titleBox.setOrientation(LinearLayout.VERTICAL);
        titleBox.setPadding(dp(10), 0, 0, 0);
        TextView title = new TextView(this);
        title.setText("JM 网络工具箱");
        title.setTextColor(0xfff3f4f6);
        title.setTextSize(22);
        title.setGravity(Gravity.START);
        titleBox.addView(title);
        TextView sub = new TextView(this);
        sub.setText("原生版 · 本机诊断 / 本地 MCP / AI 唤醒");
        sub.setTextColor(0xff9ba3ad);
        sub.setTextSize(11);
        titleBox.addView(sub);
        brandRow.addView(titleBox, new LinearLayout.LayoutParams(0, -2, 1));
        root.addView(brandRow);
        root.addView(new View(this), new LinearLayout.LayoutParams(-1, dp(8)));

        status = new TextView(this);
        status.setTextColor(0xff22c55e);
        status.setTextSize(11);
        status.setText("工具箱未连接电脑，本机功能可用");
        root.addView(status);

        root.addView(card("本机网络", "读取手机当前网卡、地址、网关和 DNS。", netText = new TextView(this), "刷新", v -> refreshNetwork()));
        netText.setTextColor(0xffd7dbe0);
        netText.setTextSize(11);
        netText.setPadding(0, dp(6), 0, 0);
        netText.setText("读取中……");

        final TextView deviceText = new TextView(this);
        deviceText.setTextColor(0xffd7dbe0);
        deviceText.setTextSize(11);
        deviceText.setPadding(0, dp(6), 0, 0);
        deviceText.setText(DeviceInfo.text(this));
        LinearLayout deviceCard = card("手机配置", "厂商、型号、系统、CPU、屏幕、内存和存储。", deviceText, "刷新", v -> deviceText.setText(DeviceInfo.text(this)));
        root.addView(deviceCard);

        LinearLayout tools = new LinearLayout(this);
        tools.setOrientation(LinearLayout.HORIZONTAL);
        tools.setPadding(0, dp(8), 0, dp(8));
        tools.addView(btn("Ping", v -> pingDialog()), weight());
        tools.addView(btn("DNS", v -> dnsDialog()), weight());
        tools.addView(btn("HTTP", v -> httpDialog()), weight());
        root.addView(tools);

        LinearLayout mcp = card("本机 MCP", "手机 AI 可以连接这个本地端点，不依赖电脑。", mcpStatus = new TextView(this), "打开", v -> mcpDialog());
        mcpStatus.setTextColor(0xff9ba3ad);
        mcpStatus.setTextSize(11);
        mcpStatus.setText(LocalMcpService.isRunning() ? "运行中 · 127.0.0.1:2872/mcp" : "未启动");
        root.addView(mcp);

        LinearLayout wake = card("AI 唤醒", "用工具箱的 read 钥匙接收 @ 唤醒通知。", wakeStatus = new TextView(this), "设置", v -> wakeDialog());
        wakeStatus.setTextColor(0xff9ba3ad);
        wakeStatus.setTextSize(11);
        wakeStatus.setText(AiWakeService.isRunning() ? "监听中" : "未启动");
        root.addView(wake);

        Button remote = btn("打开远程工具箱（需要电脑地址）", v -> remoteDialog());
        remote.setBackgroundColor(0xff1a1a22);
        remote.setTextColor(0xffd7dbe0);
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(-1, dp(42));
        rp.topMargin = dp(10);
        root.addView(remote, rp);

        TextView hint = new TextView(this);
        hint.setText("原生版先做手机本地能力；Windows 专属的服务器面板、Clash、注册表等仍在电脑端。");
        hint.setTextColor(0xff6f7a85);
        hint.setTextSize(10);
        hint.setPadding(0, dp(14), 0, 0);
        root.addView(hint);

        setContentView(scroll);
        refreshNetwork();
        requestNotifyPermission();
    }

    private int dp(int n) { return Math.round(getResources().getDisplayMetrics().density * n); }
    private LinearLayout.LayoutParams weight() { return new LinearLayout.LayoutParams(0, dp(38), 1); }

    private Button btn(String text, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextSize(12);
        b.setAllCaps(false);
        b.setOnClickListener(l);
        return b;
    }

    private LinearLayout card(String title, String desc, TextView body, String action, View.OnClickListener l) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(12), dp(10), dp(12), dp(10));
        box.setBackgroundColor(0xff12161b);
        LinearLayout.LayoutParams bp = new LinearLayout.LayoutParams(-1, -2);
        bp.bottomMargin = dp(10);
        box.setLayoutParams(bp);

        LinearLayout head = new LinearLayout(this);
        head.setOrientation(LinearLayout.HORIZONTAL);
        head.setGravity(Gravity.CENTER_VERTICAL);
        TextView t = new TextView(this);
        t.setText(title);
        t.setTextColor(0xfff3f4f6);
        t.setTextSize(14);
        head.addView(t, new LinearLayout.LayoutParams(0, -2, 1));
        Button a = btn(action, l);
        a.setTextSize(11);
        head.addView(a, new LinearLayout.LayoutParams(dp(62), dp(32)));
        box.addView(head);

        TextView d = new TextView(this);
        d.setText(desc);
        d.setTextColor(0xff7f8a95);
        d.setTextSize(10);
        d.setPadding(0, dp(3), 0, 0);
        box.addView(d);
        if (body != null) box.addView(body);
        return box;
    }

    private void refreshNetwork() {
        if (netText == null) return;
        netText.setText("读取中……");
        new Thread(() -> {
            String s = NetUtil.networkText(this);
            ui.post(() -> netText.setText(s));
        }).start();
    }

    private void pingDialog() {
        inputDialog("Ping", "主机名或 IP", "223.5.5.5", (value, result) -> new Thread(() -> {
            try { String txt = NetUtil.ping(value).toString(2); result.post(() -> result.setText(txt)); }
            catch (Exception e) { result.post(() -> result.setText("失败: " + e.getMessage())); }
        }).start());
    }

    private void dnsDialog() {
        inputDialog("DNS 解析", "域名", "www.baidu.com", (value, result) -> new Thread(() -> {
            try { String txt = NetUtil.dns(value).toString(2); result.post(() -> result.setText(txt)); }
            catch (Exception e) { result.post(() -> result.setText("失败: " + e.getMessage())); }
        }).start());
    }

    private void httpDialog() {
        inputDialog("HTTP 检测", "URL", "https://www.baidu.com/", (value, result) -> new Thread(() -> {
            try { String txt = NetUtil.http(value).toString(2); result.post(() -> result.setText(txt)); }
            catch (Exception e) { result.post(() -> result.setText("失败: " + e.getMessage())); }
        }).start());
    }

    interface InputAction { void run(String value, TextView result); }

    private void inputDialog(String title, String hint, String def, InputAction action) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setHint(hint);
        input.setText(def);
        box.addView(input);
        TextView result = new TextView(this);
        result.setTextColor(0xffd7dbe0);
        result.setTextSize(10);
        result.setPadding(0, dp(8), 0, 0);
        box.addView(result);
        new AlertDialog.Builder(this).setTitle(title).setView(box)
                .setPositiveButton("运行", (d, w) -> action.run(input.getText().toString().trim(), result))
                .setNegativeButton("关闭", null).show();
    }

    private void mcpDialog() {
        String key = LocalMcpService.getOrCreateKey(this);
        String endpoint = "http://127.0.0.1:" + LocalMcpService.PORT + "/mcp";
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);
        TextView ep = new TextView(this);
        ep.setText("端点\n" + endpoint + "\n\n钥匙\n" + key);
        ep.setTextColor(0xff22c55e);
        ep.setTextSize(11);
        ep.setTextIsSelectable(true);
        box.addView(ep);
        TextView hint = new TextView(this);
        hint.setText("手机上的 AI 客户端填这个地址和钥匙。服务只绑 127.0.0.1。");
        hint.setTextColor(0xff9ba3ad);
        hint.setTextSize(10);
        hint.setPadding(0, dp(8), 0, 0);
        box.addView(hint);
        TextView testOut = new TextView(this);
        testOut.setTextColor(0xffd7dbe0);
        testOut.setTextSize(10);
        testOut.setTextIsSelectable(true);
        box.addView(testOut);
        Button test = btn("测试本机 MCP（tools/list）", v -> {
            testOut.setText("测试中……");
            new Thread(() -> {
                String result = testLocalMcp(LocalMcpService.getOrCreateKey(MainActivity.this));
                testOut.post(() -> testOut.setText(result));
            }).start();
        });
        box.addView(test);
        Button rotate = btn("换一把新钥匙", v -> {
            String nk = "mcp_" + java.util.UUID.randomUUID().toString().replace("-", "");
            prefs.edit().putString("mcp_key", nk).apply();
            ep.setText("端点\n" + endpoint + "\n\n钥匙\n" + nk);
            copy(nk);
            toast("已换新钥匙，旧钥匙立即失效");
        });
        box.addView(rotate);
        AlertDialog d = new AlertDialog.Builder(this).setTitle("本机 MCP")
                .setView(box).setPositiveButton("启动", null)
                .setNeutralButton("复制钥匙", (dd, w) -> copy(key))
                .setNegativeButton("停止", null).create();
        d.setOnShowListener(x -> {
            d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                startService(new Intent(this, LocalMcpService.class));
                mcpStatus.setText("启动中……");
                mcpStatus.postDelayed(() -> mcpStatus.setText(LocalMcpService.isRunning()
                        ? "运行中 · 127.0.0.1:2872/mcp" : "未启动，端口可能被占用"), 900);
                toast("本机 MCP 启动中");
            });
            d.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener(v -> {
                stopService(new Intent(this, LocalMcpService.class));
                mcpStatus.setText("未启动");
            });
        });
        d.show();
    }

    private void wakeDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);
        EditText base = new EditText(this);
        base.setSingleLine(true);
        base.setHint("工具箱地址，如 http://192.168.1.10:2356");
        base.setText(prefs.getString("base_url", ""));
        box.addView(base);
        EditText key = new EditText(this);
        key.setSingleLine(true);
        key.setHint("read MCP 钥匙");
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        key.setText(prefs.getString("ai_key", ""));
        box.addView(key);

        TextView targetLabel = new TextView(this);
        targetLabel.setTextColor(0xffd7dbe0);
        targetLabel.setTextSize(11);
        targetLabel.setPadding(0, dp(8), 0, 0);
        targetLabel.setText(targetText());
        box.addView(targetLabel);

        Button pick = btn("选择要唤醒的 AI App", v -> pickTargetApp(targetLabel));
        box.addView(pick, new LinearLayout.LayoutParams(-1, dp(38)));

        android.widget.CheckBox auto = new android.widget.CheckBox(this);
        auto.setText("唤醒后自动切到目标 App 并粘贴文字");
        auto.setTextColor(0xffd7dbe0);
        auto.setTextSize(11);
        auto.setChecked(prefs.getBoolean("auto_type", false));
        box.addView(auto);

        LinearLayout permRow = new LinearLayout(this);
        permRow.setOrientation(LinearLayout.HORIZONTAL);
        Button acc = btn("无障碍设置", v -> {
            try { startActivity(new Intent(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS)); }
            catch (Exception e) { toast("打不开无障碍设置"); }
        });
        Button overlay = btn("允许后台弹出", v -> {
            if (Build.VERSION.SDK_INT >= 23) {
                try {
                    Intent i = new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                            android.net.Uri.parse("package:" + getPackageName()));
                    startActivity(i);
                } catch (Exception e) { toast("打不开悬浮窗设置"); }
            }
        });
        permRow.addView(acc, weight());
        permRow.addView(overlay, weight());
        box.addView(permRow);
        Button battery = btn("电池白名单（锁屏后保持唤醒）", v -> {
            try { startActivity(new Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)); }
            catch (Exception e) { toast("打不开电池设置"); }
        });
        box.addView(battery, new LinearLayout.LayoutParams(-1, dp(38)));

        TextView hint = new TextView(this);
        hint.setText("只填 read 钥匙；full 钥匙等于电脑 root。\n自动粘贴需要手动开无障碍；系统可能拦截后台启动，失败时会退回通知。");
        hint.setTextColor(0xffd4a72c);
        hint.setTextSize(10);
        box.addView(hint);

        AlertDialog d = new AlertDialog.Builder(this).setTitle("AI 唤醒")
                .setView(box).setPositiveButton("保存并监听", null)
                .setNegativeButton("停止", null).create();
        d.setOnShowListener(x -> {
            d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                String b = base.getText().toString().trim();
                String k = key.getText().toString().trim();
                if (b.isEmpty() || k.isEmpty()) { toast("地址和钥匙都要填"); return; }
                String oldBase = prefs.getString("base_url", "");
                android.content.SharedPreferences.Editor ed = prefs.edit()
                        .putString("base_url", b).putString("ai_key", k)
                        .putBoolean("auto_type", auto.isChecked());
                if (!b.equals(oldBase)) ed.remove("ai_since");
                ed.apply();
                requestNotifyPermission();
                startService(new Intent(this, AiWakeService.class));
                wakeStatus.setText("监听启动中");
                wakeStatus.postDelayed(() -> wakeStatus.setText(AiWakeService.isRunning() ? "监听中" : "未运行，检查钥匙/通知权限"), 1200);
            });
            d.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener(v -> {
                stopService(new Intent(this, AiWakeService.class));
                wakeStatus.setText("未启动");
            });
        });
        d.show();
    }

    private String targetText() {
        String pkg = prefs.getString("target_pkg", "");
        String label = prefs.getString("target_label", "");
        if (pkg == null || pkg.isEmpty()) return "目标 App：未选择";
        return "目标 App：" + (label == null || label.isEmpty() ? pkg : label);
    }

    private void pickTargetApp(TextView labelView) {
        android.content.pm.PackageManager pm = getPackageManager();
        Intent main = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        java.util.List<android.content.pm.ResolveInfo> list = pm.queryIntentActivities(main, 0);
        java.util.List<String> labels = new java.util.ArrayList<>();
        java.util.List<String> pkgs = new java.util.ArrayList<>();
        for (android.content.pm.ResolveInfo ri : list) {
            if (ri.activityInfo == null) continue;
            String p = ri.activityInfo.packageName;
            if (getPackageName().equals(p)) continue;
            String l = String.valueOf(ri.loadLabel(pm));
            labels.add(l);
            pkgs.add(p);
        }
        String[] arr = labels.toArray(new String[0]);
        new AlertDialog.Builder(this).setTitle("选择目标 AI App")
                .setItems(arr, (d, which) -> {
                    prefs.edit().putString("target_pkg", pkgs.get(which))
                            .putString("target_label", labels.get(which)).apply();
                    labelView.setText(targetText());
                }).setNegativeButton("取消", null).show();
    }

    private void remoteDialog() {
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setHint("http://192.168.1.10:2356");
        input.setText(prefs.getString("remote_url", ""));
        new AlertDialog.Builder(this).setTitle("远程工具箱")
                .setView(input)
                .setPositiveButton("打开", (d, w) -> {
                    String u = input.getText().toString().trim();
                    if (u.isEmpty()) return;
                    prefs.edit().putString("remote_url", u).apply();
                    startActivity(new Intent(this, RemoteActivity.class).putExtra("url", u));
                }).setNegativeButton("取消", null).show();
    }

    private String testLocalMcp(String key) {
        java.net.HttpURLConnection c = null;
        try {
            String body = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}";
            java.net.URL u = new java.net.URL("http://127.0.0.1:" + LocalMcpService.PORT + "/mcp");
            c = (java.net.HttpURLConnection) u.openConnection();
            c.setConnectTimeout(3000);
            c.setReadTimeout(5000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            c.setRequestProperty("Authorization", "Bearer " + key);
            java.io.OutputStream os = c.getOutputStream();
            os.write(body.getBytes("UTF-8"));
            os.flush();
            os.close();
            int code = c.getResponseCode();
            java.io.InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
            if (in == null) return "HTTP " + code + "，没有响应体";
            java.io.BufferedReader br = new java.io.BufferedReader(new java.io.InputStreamReader(in, "UTF-8"));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
            br.close();
            return "HTTP " + code + "\n" + sb.toString();
        } catch (Exception e) {
            return "测试失败：" + e.getMessage();
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private void copy(String s) {
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("JM", s));
        toast("已复制");
    }

    private void toast(String s) { Toast.makeText(this, s, Toast.LENGTH_SHORT).show(); }

    private void requestNotifyPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 3001);
        }
    }
}
