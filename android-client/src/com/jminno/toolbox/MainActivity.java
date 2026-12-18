package com.jminno.toolbox;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;

/**
 * JM 网络工具箱 Android 客户端。
 *
 * 这是一个远程 WebView 客户端：连接电脑或 VPS 桥接上的工具箱网页，
 * 不把 Python 后端搬到手机。MCP 测试页用于验证手机到工具箱 MCP 端点的连通性。
 */
public class MainActivity extends Activity {
    private static final String PREF = "jm_toolbox";
    private static final String KEY_URL = "base_url";
    private static final int REQ_FILE = 1001;

    private WebView web;
    private TextView status;
    private String baseUrl = "";
    private ValueCallback<Uri[]> fileCallback;
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREF, MODE_PRIVATE);
        baseUrl = prefs.getString(KEY_URL, "");

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xff0b0e11);
        setContentView(root);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(8), dp(5), dp(8), dp(5));
        bar.setBackgroundColor(0xff12161b);

        TextView title = new TextView(this);
        title.setText("JM网络工具箱");
        title.setTextColor(0xfff3f4f6);
        title.setTextSize(13);
        title.setGravity(Gravity.CENTER_VERTICAL);
        bar.addView(title, new LinearLayout.LayoutParams(0, dp(36), 1));

        status = new TextView(this);
        status.setTextColor(0xff9ba3ad);
        status.setTextSize(10);
        status.setGravity(Gravity.CENTER_VERTICAL);
        bar.addView(status, new LinearLayout.LayoutParams(dp(80), dp(36)));

        Button setup = new Button(this);
        setup.setText("设置");
        setup.setTextSize(11);
        setup.setOnClickListener(v -> showSetup(false));
        bar.addView(setup, new LinearLayout.LayoutParams(dp(56), dp(36)));

        Button mcp = new Button(this);
        mcp.setText("MCP");
        mcp.setTextSize(11);
        mcp.setOnClickListener(v -> showMcp());
        bar.addView(mcp, new LinearLayout.LayoutParams(dp(50), dp(36)));

        Button ai = new Button(this);
        ai.setText("AI");
        ai.setTextSize(11);
        ai.setOnClickListener(v -> showAiWake());
        bar.addView(ai, new LinearLayout.LayoutParams(dp(40), dp(36)));
        root.addView(bar);

        web = new WebView(this);
        web.setBackgroundColor(0xff0b0e11);
        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        configureWeb();
        web.addJavascriptInterface(new NativeBridge(), "JMNative");

        if (baseUrl == null || baseUrl.trim().isEmpty()) {
            showSetup(true);
        } else {
            loadToolbox();
        }
    }

    private int dp(int n) {
        return Math.round(getResources().getDisplayMetrics().density * n);
    }

    private void configureWeb() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setTextZoom(100);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setMediaPlaybackRequiresUserGesture(false);
        if (Build.VERSION.SDK_INT >= 21) {
            CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        }
        CookieManager.getInstance().setAcceptCookie(true);
        if (Build.VERSION.SDK_INT >= 19) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase();
                if (scheme.equals("http") || scheme.equals("https")) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (Exception e) {
                    toast("无法打开链接");
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                status.setText("已连接");
            }

            @Override
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                status.setText("连接失败");
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    if (Build.VERSION.SDK_INT >= 23 &&
                            (hasAudio(request.getResources())) &&
                            checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                        requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, 2001);
                    }
                    try {
                        request.grant(request.getResources());
                    } catch (Exception ignored) {
                    }
                });
            }

            private boolean hasAudio(String[] resources) {
                for (String r : resources) {
                    if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) return true;
                }
                return false;
            }

            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                try {
                    Intent i = new Intent(Intent.ACTION_GET_CONTENT);
                    i.addCategory(Intent.CATEGORY_OPENABLE);
                    i.setType("*/*");
                    startActivityForResult(Intent.createChooser(i, "选择文件"), REQ_FILE);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
            }
        });

        web.setDownloadListener((url, userAgent, contentDisposition, mimeType, contentLength) -> {
            try {
                DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                req.setMimeType(mimeType);
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                String cookie = CookieManager.getInstance().getCookie(url);
                if (cookie != null && !cookie.isEmpty()) req.addRequestHeader("Cookie", cookie);
                String name = URLUtil.guessFileName(url, contentDisposition, mimeType);
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
                DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                if (dm != null) {
                    dm.enqueue(req);
                    toast("已加入下载");
                }
            } catch (Exception e) {
                toast("下载失败，可在浏览器中打开");
            }
        });
    }

    private void loadToolbox() {
        String u = normalize(baseUrl);
        baseUrl = u;
        prefs.edit().putString(KEY_URL, u).apply();
        status.setText("连接中");
        web.loadUrl(u + "/");
    }

    private String normalize(String raw) {
        String u = raw == null ? "" : raw.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    private void showSetup(boolean first) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);

        TextView hint = new TextView(this);
        hint.setText("填电脑或 VPS 桥接的工具箱地址。\n例如：http://192.168.1.10:2356\n或：https://toolbox.example.com");
        hint.setTextSize(12);
        hint.setTextColor(0xff9ba3ad);
        hint.setPadding(0, 0, 0, dp(10));
        box.addView(hint);

        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint("http://192.168.1.10:2356");
        input.setText(baseUrl);
        box.addView(input);

        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle(first ? "连接工具箱" : "工具箱地址")
                .setView(box)
                .setPositiveButton("保存并打开", null)
                .setNegativeButton(first ? "退出" : "取消", null);
        AlertDialog d = b.create();
        d.setOnShowListener(x -> d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String u = normalize(input.getText().toString());
            if (!u.startsWith("http://") && !u.startsWith("https://")) {
                toast("地址要以 http:// 或 https:// 开头");
                return;
            }
            baseUrl = u;
            prefs.edit().putString(KEY_URL, u).apply();
            d.dismiss();
            loadToolbox();
        }));
        d.setOnDismissListener(x -> {
            if (first && (baseUrl == null || baseUrl.isEmpty())) finish();
        });
        d.show();
    }

    public class NativeBridge {
        @JavascriptInterface
        public void notifyAiWake(String title, String body, String id) {
            runOnUiThread(() -> AiWakeService.showWake(MainActivity.this, title, body, id));
        }
    }

    private void showAiWake() {
        if (baseUrl == null || baseUrl.isEmpty()) {
            toast("先设置工具箱地址");
            showSetup(false);
            return;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);

        TextView hint = new TextView(this);
        hint.setText("后台用 MCP 钥匙长轮询 AI 唤醒。填的钥匙只存在本机 App 私有目录，不会写进网页。\n" +
                "AI 唤醒只需要只读钥匙；full 钥匙等于电脑 root，不要随便填。\n" +
                "页面里收到唤醒时也会调用手机通知。");
        hint.setTextSize(11);
        hint.setTextColor(0xff9ba3ad);
        hint.setPadding(0, 0, 0, dp(8));
        box.addView(hint);

        EditText key = new EditText(this);
        key.setSingleLine(true);
        key.setHint("mcp_...");
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        key.setText(prefs.getString("ai_key", ""));
        box.addView(key);

        TextView status = new TextView(this);
        status.setTextSize(11);
        status.setTextColor(0xffd7dbe0);
        status.setPadding(0, dp(8), 0, 0);
        status.setText(AiWakeService.isRunning() ? "后台监听：运行中" : "后台监听：未启动");
        box.addView(status);

        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle("AI 唤醒")
                .setView(box)
                .setPositiveButton("开始监听", null)
                .setNeutralButton("停止", null)
                .setNegativeButton("关闭", null);
        AlertDialog d = b.create();
        d.setOnShowListener(x -> {
            d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                String k = key.getText().toString().trim();
                if (k.isEmpty()) {
                    toast("先填 MCP 钥匙");
                    return;
                }
                prefs.edit().putString("ai_key", k).putString("base_url", baseUrl).apply();
                requestNotifyPermission();
                startWakeService();
                status.setText("后台监听：启动中");
                status.postDelayed(() -> status.setText(AiWakeService.isRunning()
                        ? "后台监听：运行中" : "后台监听：未启动（检查钥匙或通知权限）"), 1200);
                status.postDelayed(() -> {
                    if (AiWakeService.isRunning()) status.setText("后台监听：运行中");
                }, 4000);
            });
            d.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(v -> {
                stopService(new Intent(MainActivity.this, AiWakeService.class));
                status.setText("后台监听：已停止");
            });
        });
        d.show();
    }

    private void startWakeService() {
        try {
            Intent i = new Intent(this, AiWakeService.class);
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(i);
            else startService(i);
        } catch (Exception e) {
            toast("启动监听失败：" + e.getMessage());
        }
    }

    private void requestNotifyPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 2002);
        }
    }

    private void showMcp() {
        if (baseUrl == null || baseUrl.isEmpty()) {
            toast("先设置工具箱地址");
            showSetup(false);
            return;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(18), dp(8), dp(18), 0);

        TextView ep = new TextView(this);
        final String endpoint = baseUrl + "/apps/mcp/mcp";
        ep.setText("MCP 端点：\n" + endpoint);
        ep.setTextSize(12);
        ep.setTextColor(0xff22c55e);
        ep.setTextIsSelectable(true);
        box.addView(ep);

        TextView hint = new TextView(this);
        hint.setText("在手机 AI 客户端里填这个端点和 MCP 钥匙。这里只做连通测试，不保存钥匙。");
        hint.setTextSize(11);
        hint.setTextColor(0xff9ba3ad);
        hint.setPadding(0, dp(6), 0, dp(8));
        box.addView(hint);

        EditText key = new EditText(this);
        key.setSingleLine(true);
        key.setHint("mcp_...");
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        box.addView(key);

        TextView result = new TextView(this);
        result.setTextSize(11);
        result.setTextColor(0xffd7dbe0);
        result.setPadding(0, dp(8), 0, 0);
        result.setText("等待测试");
        box.addView(result);

        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle("手机连接 MCP")
                .setView(box)
                .setPositiveButton("测试连接", null)
                .setNeutralButton("复制地址", (dd, w) -> copy(endpoint))
                .setNegativeButton("关闭", null);
        AlertDialog d = b.create();
        d.setOnShowListener(x -> d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String k = key.getText().toString().trim();
            if (k.isEmpty()) {
                result.setText("先填 MCP 钥匙");
                return;
            }
            result.setText("测试中……");
            new Thread(() -> {
                String out = testMcp(endpoint, k);
                runOnUiThread(() -> result.setText(out));
            }).start();
        }));
        d.show();
    }

    private String testMcp(String endpoint, String key) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(endpoint).openConnection();
            c.setConnectTimeout(8000);
            c.setReadTimeout(12000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            c.setRequestProperty("Authorization", "Bearer " + key);
            String body = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\",\"params\":{}}";
            OutputStream os = c.getOutputStream();
            os.write(body.getBytes("UTF-8"));
            os.close();
            int code = c.getResponseCode();
            BufferedReader br = new BufferedReader(new InputStreamReader(
                    code >= 400 ? c.getErrorStream() : c.getInputStream(), "UTF-8"));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
            br.close();
            String text = sb.toString();
            if (code == 401) return "HTTP 401：钥匙不对或已停用";
            if (code != 200) return "HTTP " + code + "\n" + cut(text);
            JSONObject j = new JSONObject(text);
            JSONObject result = j.optJSONObject("result");
            int n = result == null ? 0 : result.optJSONArray("tools") == null ? 0 : result.optJSONArray("tools").length();
            return "连接成功，MCP 返回 " + n + " 个工具\n" + cut(text);
        } catch (Exception e) {
            return "连接失败：" + e.getMessage();
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private String cut(String s) {
        if (s == null) return "";
        return s.length() > 500 ? s.substring(0, 500) + "…" : s;
    }

    private void copy(String text) {
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("JM", text));
        toast("已复制");
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_FILE) {
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null && data.getData() != null) {
                List<Uri> list = new ArrayList<>();
                list.add(data.getData());
                result = list.toArray(new Uri[0]);
            }
            if (fileCallback != null) {
                fileCallback.onReceiveValue(result);
                fileCallback = null;
            }
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.loadUrl("about:blank");
            web.destroy();
        }
        super.onDestroy();
    }
}
