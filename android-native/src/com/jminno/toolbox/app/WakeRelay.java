package com.jminno.toolbox.app;

/** 暂存一条等待输入的唤醒文本；只在本机内存里，不落盘。 */
public class WakeRelay {
    private static String pending;
    private static long at;

    public static synchronized void set(String text) {
        pending = text == null ? "" : text;
        at = System.currentTimeMillis();
    }

    public static synchronized String peek() {
        if (pending == null) return null;
        if (System.currentTimeMillis() - at > 30000L) {
            pending = null;
            return null;
        }
        return pending;
    }

    public static synchronized void clear() {
        pending = null;
        at = 0L;
    }
}
