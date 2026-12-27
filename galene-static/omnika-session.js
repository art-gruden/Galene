// Одна активна кімната на браузер.
//
// Навіщо: люди випадково лишають кімнати відкритими у фонових вкладках. Такі
// вкладки далі тримають WebRTC-з'єднання, шлють мікрофон і їдять канал та CPU
// сервера, а в кімнаті висять «привиди» того самого учасника.
//
// Як: усі сторінки Galène і сторінка входу /omnika/ спілкуються через
// BroadcastChannel (працює лише між вкладками одного браузера й одного домену).
// Коли вкладка реально заходить у кімнату, вона каже «claim» — і решта вкладок,
// які були в кімнаті, від'єднуються. Сторінка входу може сказати «close» і
// від'єднати всі. Ніяких запитів на сервер, нічого не зберігається.
//
// Вимикається через SINGLE_SESSION=off в install-galene.sh.
(function () {
    'use strict';
    if (!('BroadcastChannel' in window))
        return;

    var me = Math.random().toString(36).slice(2) + '-' + Date.now().toString(36);
    var ch;
    try {
        ch = new BroadcastChannel('galene-sessions');
    } catch (e) {
        return;
    }

    /** Чи ми справді в кімнаті (а не на екрані входу). */
    function joined() {
        try {
            return !!(serverConnection && serverConnection.group);
        } catch (e) {
            return false;
        }
    }
    function roomName() {
        try {
            if (serverConnection && serverConnection.group)
                return serverConnection.group;
        } catch (e) { /* ще не визначена */ }
        var m = location.pathname.match(/\/group\/(.*?)\/?$/);
        return m ? decodeURIComponent(m[1]) : '';
    }

    var leaving = false;
    function leave(text) {
        if (leaving || !joined())
            return;
        leaving = true;
        try {
            // та сама дія, що й кнопка «Від'єднатися»: закриває сокет,
            // усі потоки і гасить камеру з мікрофоном
            var b = document.getElementById('disconnectbutton');
            if (b && typeof b.onclick === 'function')
                b.onclick(new Event('click'));
            else
                serverConnection.close();
        } catch (e) {
            try { serverConnection.close(); } catch (e2) { /* уже закрите */ }
        }
        banner(text);
    }

    function banner(text) {
        var old = document.getElementById('omnika-left');
        if (old)
            old.remove();
        var box = document.createElement('div');
        box.id = 'omnika-left';
        box.setAttribute('style', 'position:fixed;left:0;right:0;top:0;z-index:99999;' +
            'display:flex;gap:12px;align-items:center;justify-content:center;flex-wrap:wrap;' +
            'padding:10px 14px;background:#1b1d21;color:#fff;font:14px/1.4 system-ui,sans-serif;' +
            'box-shadow:0 2px 12px rgba(0,0,0,.35)');
        var t = document.createElement('span');
        t.textContent = text;
        var back = document.createElement('button');
        back.textContent = 'Повернутися в кімнату';
        back.setAttribute('style', 'font:inherit;padding:6px 14px;border-radius:8px;border:0;' +
            'background:#2f6df6;color:#fff;cursor:pointer');
        back.onclick = function () { location.reload(); };
        var hide = document.createElement('button');
        hide.textContent = '✕';
        hide.title = 'Сховати';
        hide.setAttribute('style', 'font:inherit;padding:6px 10px;border-radius:8px;' +
            'border:1px solid rgba(255,255,255,.3);background:transparent;color:#fff;cursor:pointer');
        hide.onclick = function () { box.remove(); };
        box.append(t, back, hide);
        document.body.appendChild(box);
    }

    ch.onmessage = function (e) {
        var m = (e && e.data) || {};
        if (!m.type || m.from === me)
            return;
        if (m.type === 'claim')
            leave('Ви відкрили іншу кімнату, тому цей сеанс завершено.');
        else if (m.type === 'close')
            leave('Сеанс завершено зі сторінки входу.');
        else if (m.type === 'ping' && joined())
            ch.postMessage({ type: 'pong', from: me, room: roomName() });
    };

    // Оголошуємося лише коли справді зайшли в кімнату: просто відкритий
    // екран входу нікого не має виганяти.
    var was = false;
    setInterval(function () {
        var now = joined();
        if (now && !was) {
            leaving = false;
            ch.postMessage({ type: 'claim', from: me, room: roomName() });
        }
        was = now;
    }, 1000);

    window.addEventListener('pagehide', function () {
        try { ch.close(); } catch (e) { /* байдуже */ }
    });
})();
