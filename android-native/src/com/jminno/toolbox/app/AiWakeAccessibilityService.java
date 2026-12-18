package com.jminno.toolbox.app;

import android.accessibilityservice.AccessibilityService;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

/**
 * 可选的“唤醒后在目标 AI App 里粘贴文字”代理。
 * 只有用户在设置里明确选了目标 App 并打开开关才工作。
 */
public class AiWakeAccessibilityService extends AccessibilityService {
    private static volatile AiWakeAccessibilityService instance;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean pasting = false;
    private int attempts = 0;

    public static boolean isConnected() {
        return instance != null;
    }

    public static void poke() {
        AiWakeAccessibilityService svc = instance;
        if (svc != null) svc.schedulePaste();
    }

    @Override
    public void onServiceConnected() {
        instance = this;
        super.onServiceConnected();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null) return;
        String target = getSharedPreferences("jm_native", MODE_PRIVATE).getString("target_pkg", "");
        if (target == null || target.isEmpty()) return;
        if (!getSharedPreferences("jm_native", MODE_PRIVATE).getBoolean("auto_type", false)) return;
        CharSequence pkg = event.getPackageName();
        if (pkg == null || !target.contentEquals(pkg)) return;
        if (WakeRelay.peek() == null) return;
        schedulePaste();
    }

    private void schedulePaste() {
        if (pasting) return;
        pasting = true;
        attempts = 0;
        handler.postDelayed(this::attemptPaste, 500);
    }

    private void attemptPaste() {
        if (WakeRelay.peek() == null) {
            pasting = false;
            return;
        }
        if (!getSharedPreferences("jm_native", MODE_PRIVATE).getBoolean("auto_type", false)) {
            pasting = false;
            return;
        }
        AccessibilityNodeInfo root = null;
        try {
            root = getRootInActiveWindow();
        } catch (Throwable ignored) {
        }
        String target = getSharedPreferences("jm_native", MODE_PRIVATE).getString("target_pkg", "");
        CharSequence rootPkg = root == null ? null : root.getPackageName();
        if (rootPkg == null || target == null || !target.contentEquals(rootPkg)) {
            attempts++;
            if (attempts < 12) handler.postDelayed(this::attemptPaste, 700);
            else pasting = false;
            return;
        }
        AccessibilityNodeInfo edit = findEditable(root);
        if (edit != null) {
            String text = WakeRelay.peek();
            boolean ok = false;
            try {
                Bundle args = new Bundle();
                args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
                ok = edit.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
            } catch (Throwable ignored) {
            }
            if (!ok) {
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    if (cm != null) {
                        cm.setPrimaryClip(ClipData.newPlainText("JM AI", text));
                        edit.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
                        ok = edit.performAction(AccessibilityNodeInfo.ACTION_PASTE);
                    }
                } catch (Throwable ignored) {
                }
            }
            if (ok) {
                WakeRelay.clear();
                pasting = false;
                return;
            }
        }
        attempts++;
        if (attempts < 12) {
            handler.postDelayed(this::attemptPaste, 700);
        } else {
            pasting = false;
        }
    }

    private AccessibilityNodeInfo findEditable(AccessibilityNodeInfo node) {
        return findEditable(node, 0);
    }

    private AccessibilityNodeInfo findEditable(AccessibilityNodeInfo node, int depth) {
        if (node == null || depth > 30) return null;
        try {
            if (node.isEditable() && node.isVisibleToUser()) return node;
            for (int i = 0; i < node.getChildCount(); i++) {
                AccessibilityNodeInfo child = node.getChild(i);
                AccessibilityNodeInfo hit = findEditable(child, depth + 1);
                if (hit != null) return hit;
            }
        } catch (Throwable ignored) {
        }
        return null;
    }

    @Override
    public void onInterrupt() {
    }

    @Override
    public void onDestroy() {
        instance = null;
        super.onDestroy();
    }
}
