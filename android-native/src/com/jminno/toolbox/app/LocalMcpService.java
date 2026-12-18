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

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

/**
 * 手机本地 MCP 服务：127.0.0.1:2872，钥匙认证。
 * 工具只做手机本地网络探测和通知，不依赖电脑。
 */
public class LocalMcpService extends Service {
    public static final int PORT = 2872;
    private static final String CHANNEL = "jm_local_mcp";
    private static final int FG_ID = 1003;
    private static final int MAX_BODY = 1024 * 1024;
    private static volatile boolean running = false;
    private ServerSocket server;
    private Thread worker;

    public static boolean isRunning() { return running; }

    public static String getOrCreateKey(Context ctx) {
        SharedPreferences p = ctx.getSharedPreferences("jm_native", MODE_PRIVATE);
        String k = p.getString("mcp_key", "");
        if (k == null || k.isEmpty()) {
            k = "mcp_" + UUID.randomUUID().toString().replace("-", "");
            p.edit().putString("mcp_key", k).apply();
        }
        return k;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null && nm.getNotificationChannel(CHANNEL) == null) {
                NotificationChannel ch = new NotificationChannel(CHANNEL, "手机 MCP", NotificationManager.IMPORTANCE_LOW);
                nm.createNotificationChannel(ch);
            }
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL) : new Notification.Builder(this);
        Intent it = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 3, it,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        b.setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle("JM 网络工具箱")
                .setContentText("手机 MCP 运行中 · 127.0.0.1:" + PORT)
                .setContentIntent(pi).setOngoing(true);
        try {
            startForeground(FG_ID, b.build());
        } catch (Throwable t) {
            Log.w("JmLocalMcp", "startForeground failed: " + t);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker == null || !worker.isAlive()) {
            running = true;
            worker = new Thread(this::serve, "jm-local-mcp");
            worker.start();
        }
        return START_STICKY;
    }

    private void serve() {
        try {
            server = new ServerSocket(PORT, 20, InetAddress.getByName("127.0.0.1"));
            while (running) {
                try {
                    Socket s = server.accept();
                    new Thread(() -> handle(s), "jm-mcp-conn").start();
                } catch (Exception e) {
                    if (running) Log.w("JmLocalMcp", e.toString());
                }
            }
        } catch (Exception e) {
            Log.w("JmLocalMcp", "listen failed: " + e);
        } finally {
            running = false;
            stopSelf();
        }
    }

    private void handle(Socket s) {
        try {
            s.setSoTimeout(15000);
            InputStream in = new BufferedInputStream(s.getInputStream());
            ByteArrayOutputStream hb = new ByteArrayOutputStream();
            int state = 0;
            while (state < 4) {
                int c = in.read();
                if (c < 0) break;
                hb.write(c);
                if ((state == 0 || state == 2) && c == '\r') state++;
                else if ((state == 1 || state == 3) && c == '\n') state++;
                else state = 0;
            }
            String head = hb.toString("UTF-8");
            String[] lines = head.split("\r\n");
            String requestMethod = "";
            if (lines.length > 0) {
                String[] first = lines[0].trim().split("\\s+");
                if (first.length > 0) requestMethod = first[0];
            }
            int len = 0;
            String auth = "";
            for (String line : lines) {
                int c = line.indexOf(':');
                if (c <= 0) continue;
                String k = line.substring(0, c).trim().toLowerCase();
                String v = line.substring(c + 1).trim();
                if (k.equals("content-length")) {
                    try {
                        len = Integer.parseInt(v);
                    } catch (Exception e) {
                        writeHttp(s, 400, "{\"error\":\"Content-Length 不合法\"}");
                        return;
                    }
                }
                if (k.equals("authorization")) auth = v;
                if (k.equals("x-jm-mcp-key")) auth = "Bearer " + v;
            }
            if (len < 0 || len > MAX_BODY) {
                writeHttp(s, 413, "{\"error\":\"请求体太大\"}");
                return;
            }
            if (!"POST".equalsIgnoreCase(requestMethod)) {
                writeHttp(s, 405, "{\"error\":\"只接受 POST\"}");
                return;
            }
            byte[] body = new byte[len];
            int off = 0;
            while (off < len) {
                int n = in.read(body, off, len - off);
                if (n < 0) break;
                off += n;
            }
            String raw = new String(body, 0, off, StandardCharsets.UTF_8);
            String key = getOrCreateKey(this);
            String token = auth.toLowerCase().startsWith("bearer ") ? auth.substring(7).trim() : "";
            if (!key.equals(token)) {
                writeHttp(s, 401, "{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32002,\"message\":\"缺少或错误的 MCP 钥匙\"}}");
            } else if (isNotification(raw)) {
                writeHttp(s, 202, "");
            } else {
                writeHttp(s, 200, rpc(raw));
            }
        } catch (Throwable t) {
            Log.w("JmLocalMcp", t.toString());
        } finally {
            try { s.close(); } catch (Exception ignored) {}
        }
    }

    private boolean isNotification(String raw) {
        try {
            return new JSONObject(raw).optString("method", "").startsWith("notifications/");
        } catch (Exception e) {
            return false;
        }
    }

    private void writeHttp(Socket s, int code, String body) {
        try {
            byte[] resp = body == null ? new byte[0] : body.getBytes(StandardCharsets.UTF_8);
            String status;
            if (code == 202) status = "202 Accepted";
            else if (code == 400) status = "400 Bad Request";
            else if (code == 401) status = "401 Unauthorized";
            else if (code == 405) status = "405 Method Not Allowed";
            else if (code == 413) status = "413 Payload Too Large";
            else status = "200 OK";
            String extra = code == 405 ? "Allow: POST\r\n" : "";
            OutputStream os = s.getOutputStream();
            os.write(("HTTP/1.1 " + status + "\r\n"
                    + "Content-Type: application/json; charset=utf-8\r\n"
                    + "Content-Length: " + resp.length + "\r\n"
                    + extra
                    + "Connection: close\r\n\r\n").getBytes(StandardCharsets.UTF_8));
            if (resp.length > 0) os.write(resp);
            os.flush();
        } catch (Exception e) {
            Log.w("JmLocalMcp", "write failed: " + e);
        }
    }

    private String rpc(String raw) {
        try {
            JSONObject q = new JSONObject(raw);
            Object rid = q.opt("id");
            String method = q.optString("method", "");
            if (method.startsWith("notifications/")) return "";
            if (method.equals("initialize")) {
                JSONObject r = new JSONObject();
                r.put("protocolVersion", "2024-11-05");
                r.put("capabilities", new JSONObject().put("tools", new JSONObject().put("listChanged", false)));
                r.put("serverInfo", new JSONObject().put("name", "jm-phone").put("version", "20261023"));
                return ok(rid, r);
            }
            if (method.equals("ping")) return ok(rid, new JSONObject());
            if (method.equals("tools/list")) {
                JSONArray tools = new JSONArray();
                tools.put(tool("phone_network", "读取手机当前网络、地址、网关和 DNS。", new JSONObject()));
                tools.put(tool("phone_ping", "在手机上 ping 一个主机。",
                        new JSONObject().put("host", new JSONObject().put("type", "string"))));
                tools.put(tool("phone_dns", "在手机上解析一个域名。",
                        new JSONObject().put("name", new JSONObject().put("type", "string"))));
                tools.put(tool("phone_http", "在手机上 GET 一个 URL。",
                        new JSONObject().put("url", new JSONObject().put("type", "string"))));
                tools.put(tool("phone_notify", "在手机上弹一条通知。",
                        new JSONObject().put("title", new JSONObject().put("type", "string"))
                                .put("body", new JSONObject().put("type", "string"))));
                return ok(rid, new JSONObject().put("tools", tools));
            }
            if (method.equals("tools/call")) {
                JSONObject p = q.optJSONObject("params");
                String name = p == null ? "" : p.optString("name", "");
                JSONObject a = p == null ? new JSONObject() : p.optJSONObject("arguments");
                if (a == null) a = new JSONObject();
                JSONObject result;
                try {
                    if (name.equals("phone_network")) result = NetUtil.networkJson(this);
                    else if (name.equals("phone_ping")) result = NetUtil.ping(a.optString("host", ""));
                    else if (name.equals("phone_dns")) result = NetUtil.dns(a.optString("name", ""));
                    else if (name.equals("phone_http")) result = NetUtil.http(a.optString("url", ""));
                    else if (name.equals("phone_notify")) {
                        String title = a.optString("title", "JM");
                        String body = a.optString("body", "");
                        notifyLocal(title, body);
                        result = new JSONObject().put("ok", true);
                    } else {
                        return error(rid, -32602, "未知工具: " + name);
                    }
                } catch (Exception e) {
                    result = new JSONObject().put("ok", false).put("error", e.toString());
                }
                JSONObject content = new JSONObject();
                content.put("content", new JSONArray().put(new JSONObject().put("type", "text")
                        .put("text", result.toString())));
                content.put("isError", !result.optBoolean("ok", true));
                return ok(rid, content);
            }
            return error(rid, -32601, "不支持的方法: " + method);
        } catch (Exception e) {
            return "{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32700,\"message\":\"JSON 错误\"}}";
        }
    }

    private JSONObject tool(String name, String desc, JSONObject props) throws Exception {
        JSONObject schema = new JSONObject().put("type", "object").put("properties", props)
                .put("additionalProperties", false);
        JSONArray req = new JSONArray();
        if (props.has("host")) req.put("host");
        if (props.has("name")) req.put("name");
        if (props.has("url")) req.put("url");
        if (props.has("title")) req.put("title");
        if (props.has("body")) req.put("body");
        if (req.length() > 0) schema.put("required", req);
        return new JSONObject().put("name", name).put("description", desc).put("inputSchema", schema);
    }

    private String ok(Object id, JSONObject result) {
        try {
            return new JSONObject().put("jsonrpc", "2.0").put("id", id == null ? JSONObject.NULL : id)
                    .put("result", result).toString();
        } catch (Exception e) { return "{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32603,\"message\":\"内部错误\"}}"; }
    }

    private String error(Object id, int code, String msg) {
        try {
            return new JSONObject().put("jsonrpc", "2.0").put("id", id == null ? JSONObject.NULL : id)
                    .put("error", new JSONObject().put("code", code).put("message", msg)).toString();
        } catch (Exception e) { return "{}"; }
    }

    private void notifyLocal(String title, String body) {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm == null) return;
            if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel("jm_local_msg") == null) {
                nm.createNotificationChannel(new NotificationChannel("jm_local_msg", "手机消息", NotificationManager.IMPORTANCE_HIGH));
            }
            Notification.Builder b = Build.VERSION.SDK_INT >= 26
                    ? new Notification.Builder(this, "jm_local_msg") : new Notification.Builder(this);
            b.setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(title)
                    .setContentText(body).setAutoCancel(true);
            nm.notify((int) (System.currentTimeMillis() & 0x7fffffff), b.build());
        } catch (Exception ignored) {}
    }

    @Override
    public void onDestroy() {
        running = false;
        try { if (server != null) server.close(); } catch (Exception ignored) {}
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }
}
