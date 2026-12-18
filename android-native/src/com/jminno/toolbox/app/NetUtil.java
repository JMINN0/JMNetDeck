package com.jminno.toolbox.app;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkInfo;
import android.net.RouteInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;

/** 手机本地网络探测，不依赖电脑端。 */
public class NetUtil {
    public static JSONObject networkJson(Context ctx) throws Exception {
        JSONObject out = new JSONObject();
        ConnectivityManager cm = (ConnectivityManager) ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
        Network net = cm == null ? null : cm.getActiveNetwork();
        out.put("connected", net != null);
        if (net == null) return out;
        NetworkInfo ni = cm.getNetworkInfo(net);
        out.put("type", ni == null ? "" : String.valueOf(ni.getTypeName()));
        LinkProperties lp = cm.getLinkProperties(net);
        if (lp == null) return out;
        out.put("interface", lp.getInterfaceName() == null ? "" : lp.getInterfaceName());
        JSONArray addrs = new JSONArray();
        for (LinkAddress a : lp.getLinkAddresses()) addrs.put(a.getAddress().getHostAddress());
        out.put("addresses", addrs);
        JSONArray dns = new JSONArray();
        for (InetAddress a : lp.getDnsServers()) dns.put(a.getHostAddress());
        out.put("dns", dns);
        JSONArray routes = new JSONArray();
        for (RouteInfo r : lp.getRoutes()) {
            if (r.isDefaultRoute()) routes.put(r.getGateway() == null ? "direct" : r.getGateway().getHostAddress());
        }
        out.put("gateways", routes);
        return out;
    }

    public static String networkText(Context ctx) {
        try {
            JSONObject j = networkJson(ctx);
            StringBuilder sb = new StringBuilder();
            sb.append("连接: ").append(j.optBoolean("connected") ? "在线" : "离线").append("\n");
            sb.append("类型: ").append(j.optString("type")).append("\n");
            sb.append("网卡: ").append(j.optString("interface")).append("\n");
            JSONArray a = j.optJSONArray("addresses");
            if (a != null) for (int i = 0; i < a.length(); i++) sb.append("地址: ").append(a.optString(i)).append("\n");
            JSONArray d = j.optJSONArray("dns");
            if (d != null) for (int i = 0; i < d.length(); i++) sb.append("DNS: ").append(d.optString(i)).append("\n");
            JSONArray g = j.optJSONArray("gateways");
            if (g != null) for (int i = 0; i < g.length(); i++) sb.append("网关: ").append(g.optString(i)).append("\n");
            return sb.toString().trim();
        } catch (Exception e) {
            return "读取失败: " + e.getMessage();
        }
    }

    public static JSONObject ping(String host) throws Exception {
        if (host == null || host.trim().isEmpty() || host.trim().startsWith("-")) {
            throw new IllegalArgumentException("主机名不合法");
        }
        host = host.trim();
        JSONObject out = new JSONObject();
        List<String> cmd = new ArrayList<>();
        cmd.add("/system/bin/ping");
        cmd.add("-c"); cmd.add("4");
        cmd.add("-W"); cmd.add("2");
        cmd.add(host);
        Process p = Runtime.getRuntime().exec(cmd.toArray(new String[0]));
        BufferedReader br = new BufferedReader(new InputStreamReader(p.getInputStream()));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = br.readLine()) != null) sb.append(line).append("\n");
        br.close();
        int rc = p.waitFor();
        out.put("ok", rc == 0);
        out.put("host", host);
        out.put("output", sb.toString().trim());
        return out;
    }

    public static JSONObject dns(String name) throws Exception {
        JSONObject out = new JSONObject();
        InetAddress[] all = InetAddress.getAllByName(name);
        JSONArray arr = new JSONArray();
        for (InetAddress a : all) arr.put(a.getHostAddress());
        out.put("ok", true);
        out.put("name", name);
        out.put("addresses", arr);
        return out;
    }

    public static JSONObject http(String url) throws Exception {
        if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) {
            throw new IllegalArgumentException("只支持 http 或 https");
        }
        if (url.contains("127.0.0.1") || url.contains("localhost") || url.contains("[::1]")) {
            throw new IllegalArgumentException("不允许访问本机回环地址");
        }
        JSONObject out = new JSONObject();
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(8000);
            c.setReadTimeout(10000);
            c.setRequestMethod("GET");
            int code = c.getResponseCode();
            java.io.InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
            StringBuilder sb = new StringBuilder();
            if (in != null) {
                BufferedReader br = new BufferedReader(new InputStreamReader(in, "UTF-8"));
                String line;
                while ((line = br.readLine()) != null && sb.length() < 4000) sb.append(line).append("\n");
                br.close();
            }
            out.put("ok", code >= 200 && code < 400);
            out.put("status", code);
            out.put("body", sb.toString().trim());
        } finally {
            if (c != null) c.disconnect();
        }
        return out;
    }
}
