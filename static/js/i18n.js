// i18n.js - L25极简国际化字典
// 不引入前端框架，原生JS实现

const i18n = {
    en: {
        // 头部
        title: "Network Toolbox",
        status_running: "Running",
        status_offline: "Offline",
        
        // 网络信息
        network_info: "Network Info",
        ipv4: "IPv4 Address",
        ipv6: "IPv6 Address",
        connected: "Connected",
        disconnected: "Disconnected",
        copy: "Copy",
        copied: "Copied",
        
        // 功能解锁
        unlock_features: "Unlock Features",
        unlock_desc: "Enter access password to unlock advanced features",
        enter_password: "Enter access password",
        unlock: "Unlock",
        features_unlocked: "Features unlocked",
        
        // 密码初始化
        init_password: "Initialize Password",
        init_desc: "Set a password to secure the toolbox",
        enter_new_password: "Enter password (min 4 chars)",
        confirm_password: "Confirm password",
        password_set: "Password initialized",
        passwords_match: "Passwords do not match",
        
        // 文件传输
        file_transfer: "File Transfer",
        upload_dir: "Upload Directory",
        change_path: "Change Path",
        disk_space: "Disk Space",
        upload_here: "Upload files here",
        drag_drop: "Drag & drop or click to select",
        uploading: "Uploading...",
        
        // 文件列表
        filename: "Filename",
        size: "Size",
        action: "Action",
        preview: "Preview",
        download: "Download",
        delete: "Delete",
        share_link: "Share Link",
        link_copied: "Link copied",
        deleted: "Deleted",
        delete_failed: "Delete failed",
        
        // 路径选择
        select_path: "Select Path",
        custom_path: "Custom path",
        popular_paths: "Popular paths",
        confirm: "Confirm",
        cancel: "Cancel",
        path_updated: "Path updated",
        update_failed: "Update failed",
        
        // 影院入口
        cinema: "P2P Cinema",
        cinema_desc: "P2P synchronized video playback",
        enter_cinema: "Enter Cinema",
        cinema_features: "Sync playback, Real-time chat",
        host_instruction: "Host: Create room and select video",
        viewer_instruction: "Viewer: Enter room code to join",
        room_name: "Room name",
        create_room: "Create Room",
        
        // 聊天
        chat: "Chat",
        chat_desc: "Communicate with connected users",
        online_users: "Online",
        type_message: "Type a message",
        send: "Send",
        
        // 操作日志
        operation_log: "Operation Log",
        log_desc: "Recent file operations",
        
        // 黑名单
        blacklist: "Blacklist",
        no_blacklist: "No blacklist",
        remove: "Remove",
        blacklisted: "Blacklisted",
        blacklist_updated: "Blacklist updated",
        
        // 角色
        set_admin: "Set as Admin",
        set_guest: "Set as Guest",
        role_updated: "User role updated",
        
        // 错误
        wrong_password: "Wrong password",
        verification_failed: "Verification failed",
        operation_failed: "Operation failed",
        network_error: "Network error",
        ffmpeg_error: "FFmpeg processing error",
        
        // 影院内部
        cinema_chat: "Cinema Chat",
        cinema_chat_input: "Type a message",
        cinema_send: "Send",
        waiting_host: "Waiting for host...",
        room_created: "Room created",
        room_joined: "Joined room",
        video_selected: "Video selected",
        playback_sync: "Playback synchronized",
        buffer_waiting: "Buffering...",
        resume_play: "Resume"
    },
    
    zh: {
        // 头部
        title: "JMNetDeck",
        status_running: "运行中",
        status_offline: "离线",
        
        // 网络信息
        network_info: "网络信息",
        ipv4: "IPv4地址",
        ipv6: "IPv6地址",
        connected: "已连接",
        disconnected: "未连接",
        copy: "复制",
        copied: "已复制",
        
        // 功能解锁
        unlock_features: "解锁功能",
        unlock_desc: "输入访问密码解锁高级功能",
        enter_password: "输入访问密码",
        unlock: "解锁",
        features_unlocked: "功能已解锁",
        
        // 密码初始化
        init_password: "初始化密码",
        init_desc: "设置密码以保护工具箱",
        enter_new_password: "输入密码（至少8位）",
        confirm_password: "确认密码",
        password_set: "密码已初始化",
        passwords_match: "两次密码不一致",
        
        // 文件传输
        file_transfer: "文件传输",
        upload_dir: "上传目录",
        change_path: "修改路径",
        disk_space: "磁盘空间",
        upload_here: "在此上传文件",
        drag_drop: "拖放或点击选择文件",
        uploading: "上传中...",
        
        // 文件列表
        filename: "文件名",
        size: "大小",
        action: "操作",
        preview: "预览",
        download: "下载",
        delete: "删除",
        share_link: "分享链接",
        link_copied: "链接已复制",
        deleted: "已删除",
        delete_failed: "删除失败",
        
        // 路径选择
        select_path: "选择路径",
        custom_path: "自定义路径",
        popular_paths: "常用路径",
        confirm: "确认",
        cancel: "取消",
        path_updated: "路径已修改",
        update_failed: "修改失败",
        
        // 影院入口
        cinema: "P2P影院",
        cinema_desc: "P2P同步视频播放",
        enter_cinema: "进入影院",
        cinema_features: "同步播放、实时聊天",
        host_instruction: "房主：创建房间并选择视频",
        viewer_instruction: "观众：输入房间号加入",
        room_name: "房间名称",
        create_room: "创建房间",
        
        // 聊天
        chat: "聊天",
        chat_desc: "与已连接用户交流",
        online_users: "在线",
        type_message: "输入消息",
        send: "发送",
        
        // 操作日志
        operation_log: "操作日志",
        log_desc: "最近的文件操作记录",
        
        // 黑名单
        blacklist: "黑名单",
        no_blacklist: "无黑名单",
        remove: "移除",
        blacklisted: "已被拉黑",
        blacklist_updated: "黑名单已更新",
        
        // 角色
        set_admin: "设为管理员",
        set_guest: "设为访客",
        role_updated: "用户角色已更新",
        
        // 错误
        wrong_password: "密码错误",
        verification_failed: "验证失败",
        operation_failed: "操作失败",
        network_error: "网络错误",
        ffmpeg_error: "FFmpeg处理错误",
        
        // 影院内部
        cinema_chat: "影院聊天",
        cinema_chat_input: "输入消息",
        cinema_send: "发送",
        waiting_host: "等待房主...",
        room_created: "房间已创建",
        room_joined: "已加入房间",
        video_selected: "视频已选择",
        playback_sync: "播放已同步",
        buffer_waiting: "缓冲中...",
        resume_play: "继续播放"
    }
};

// 当前语言（从localStorage读取）
let currentLang = localStorage.getItem('lang') || 'zh';

// 切换语言
function switchLang(lang) {
    currentLang = lang;
    localStorage.setItem('lang', lang);
    applyLang();
}

// 应用语言到DOM
function applyLang() {
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.dataset.i18n;
        if (i18n[currentLang][key]) {
            el.innerText = i18n[currentLang][key];
        }
    });
    
    // 更新placeholder
    document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
        const key = el.dataset.i18nPlaceholder;
        if (i18n[currentLang][key]) {
            el.placeholder = i18n[currentLang][key];
        }
    });
    
    // 更新语言切换按钮显示
    const langBtn = document.getElementById('langToggleBtn');
    if (langBtn) {
        langBtn.innerText = currentLang === 'zh' ? 'EN' : '中文';
    }
}

// 获取翻译文本
function t(key) {
    return i18n[currentLang][key] || key;
}

// 页面加载后应用语言
document.addEventListener('DOMContentLoaded', applyLang);