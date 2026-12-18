// 影院UI补丁 - 覆盖房间列表渲染

// 覆盖loadCinemaRooms函数
window.loadCinemaRooms = async function() {
    try {
        const r = await fetch('/cinema/rooms');
        const d = await r.json();
        const container = document.getElementById('cinemaRoomList');
        if (!container) return;
        
        if (!d.rooms || d.rooms.length === 0) {
            container.innerHTML = '<div class="rooms-empty">暂无房间，创建一个开始观影</div>';
            return;
        }
        
        container.innerHTML = d.rooms.map(room => `
            <div class="room-card" onclick="joinCinemaByName('${room.room_name}')">
                <div class="room-card-header">
                    <div class="room-name">${room.room_name}</div>
                    ${room.has_video ? '<span class="room-badge">播放中</span>' : ''}
                </div>
                <div class="room-video-name">${room.video_name || '等待视频...'}</div>
                <div class="room-stats">
                    <span><i class="fas fa-users"></i> ${room.viewer_count}人</span>
                </div>
            </div>
        `).join('');
    } catch(e) {
        console.error('加载房间失败', e);
    }
};

console.log('✓ 影院UI补丁已加载');