(function () {
    'use strict';

    var TOKEN_KEY = 'access_token';
    var ROLE_KEY = 'user_role';
    var EXPIRY_BUFFER_SEC = 10;
    var redirecting = false;

    var scriptEl = document.currentScript;
    var rolesAttr = scriptEl ? (scriptEl.getAttribute('data-roles') || '').trim() : '';
    var allowedRoles = rolesAttr
        ? rolesAttr.split(',').map(function (r) { return r.trim(); }).filter(Boolean)
        : [];

    function decodeJwtPayload(token) {
        try {
            if (!token || typeof token !== 'string') return null;
            var parts = token.split('.');
            if (parts.length !== 3) return null;
            var b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
            while (b64.length % 4 !== 0) b64 += '=';
            return JSON.parse(atob(b64));
        } catch (e) {
            return null;
        }
    }

    function isTokenExpired(token) {
        var payload = decodeJwtPayload(token);
        if (!payload || typeof payload.exp !== 'number') return true;
        var nowSec = Math.floor(Date.now() / 1000);
        return payload.exp <= (nowSec + EXPIRY_BUFFER_SEC);
    }

    function clearSession() {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(ROLE_KEY);
    }

    function buildLoginUrl(reason) {
        var params = new URLSearchParams();
        if (reason) params.set('expired', '1');
        var currentPath = window.location.pathname + window.location.search;
        if (currentPath && currentPath !== '/' && currentPath.indexOf('/login') !== 0) {
            params.set('next', currentPath);
        }
        var qs = params.toString();
        return '/login' + (qs ? ('?' + qs) : '');
    }

    function forceLogin(reason) {
        if (redirecting) return;
        redirecting = true;
        clearSession();
        window.location.replace(buildLoginUrl(reason));
    }

    function checkRoleAllowed(role) {
        if (!allowedRoles.length) return true;
        return allowedRoles.indexOf(role) !== -1;
    }

    function revealPage() {
        document.documentElement.style.visibility = '';
    }

    // 1. Cek sinkron sebelum <body> dirender: cegah tampilan dashboard kosongan
    var token = localStorage.getItem(TOKEN_KEY);
    if (!token) {
        document.documentElement.style.visibility = 'hidden';
        forceLogin(false);
        return;
    }
    if (isTokenExpired(token)) {
        document.documentElement.style.visibility = 'hidden';
        forceLogin(true);
        return;
    }

    var cachedRole = localStorage.getItem(ROLE_KEY);
    if (cachedRole && !checkRoleAllowed(cachedRole)) {
        document.documentElement.style.visibility = 'hidden';
        window.location.replace('/?denied=1');
        return;
    }

    // Sembunyikan sesaat (~5ms di LAN) sambil verifikasi token ke /api/auth/me
    document.documentElement.style.visibility = 'hidden';
    var revealFallback = setTimeout(revealPage, 1500);

    // 2. Intercept global window.fetch: setiap respons 401 langsung paksa login ulang
    var nativeFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
        var url = typeof input === 'string' ? input : (input && input.url ? input.url : '');
        var isLoginCall = url.indexOf('/api/auth/login') !== -1;

        if (!isLoginCall) {
            var curTok = localStorage.getItem(TOKEN_KEY);
            if (!curTok || isTokenExpired(curTok)) {
                forceLogin(true);
                return Promise.resolve(new Response(JSON.stringify({ detail: 'Sesi telah berakhir' }), {
                    status: 401,
                    headers: { 'Content-Type': 'application/json' }
                }));
            }
        }

        return nativeFetch(input, init).then(function (response) {
            if (response.status === 401 && !isLoginCall) {
                forceLogin(true);
            }
            return response;
        });
    };

    // 3. Verifikasi sesi ke server (/api/auth/me) — tangkap token invalid/user nonaktif/clock skew
    var lastVerifyMs = 0;
    function verifySessionWithServer(isInitial) {
        var curTok = localStorage.getItem(TOKEN_KEY);
        if (!curTok || isTokenExpired(curTok)) {
            forceLogin(true);
            return;
        }
        lastVerifyMs = Date.now();
        nativeFetch('/api/auth/me', {
            headers: { 'Authorization': 'Bearer ' + curTok }
        }).then(function (res) {
            if (res.status === 401 || res.status === 403) {
                forceLogin(true);
                return null;
            }
            if (!res.ok) return null;
            return res.json();
        }).then(function (user) {
            if (redirecting) return;
            if (user && user.role) {
                localStorage.setItem(ROLE_KEY, user.role);
                if (!checkRoleAllowed(user.role)) {
                    window.location.replace('/?denied=1');
                    return;
                }
            }
            if (isInitial) {
                clearTimeout(revealFallback);
                revealPage();
            }
        }).catch(function () {
            // Jika server sementara tidak terjangkau (bukan 401), tetap tampilkan halaman
            if (isInitial && !redirecting) {
                clearTimeout(revealFallback);
                revealPage();
            }
        });
    }

    verifySessionWithServer(true);

    // 4. Cek ulang saat user kembali ke tab setelah lama ditinggal / sleep
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState !== 'visible') return;
        var curTok = localStorage.getItem(TOKEN_KEY);
        if (!curTok || isTokenExpired(curTok)) {
            forceLogin(true);
            return;
        }
        if (Date.now() - lastVerifyMs > 60000) {
            verifySessionWithServer(false);
        }
    });

    // 5. Cek berkala tiap 60 detik agar tab yang dibiarkan terbuka langsung logout saat sesi habis
    setInterval(function () {
        var curTok = localStorage.getItem(TOKEN_KEY);
        if (!curTok || isTokenExpired(curTok)) {
            forceLogin(true);
        }
    }, 60000);

    // 6. Sinkronisasi antar tab: logout di 1 tab -> tab lain ikut keluar
    window.addEventListener('storage', function (e) {
        if (e.key === TOKEN_KEY && !e.newValue) {
            forceLogin(false);
        }
    });

    window.AuthGuard = {
        isTokenExpired: isTokenExpired,
        logout: function () { forceLogin(false); },
        verifyNow: function () { verifySessionWithServer(false); }
    };
})();
