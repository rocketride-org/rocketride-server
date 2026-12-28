This is a vcpkg overlay port for `openssl`.

It is an unchanged copy of the upstream vcpkg port at commit `d7174ea7ca`
(openssl `3.5.10`).

Why it exists: the vcpkg release pinned in `package.json` has OpenSSL 3.6.3.
The 3.6 series has been out of support since 2026-11-01 and gets no more
security fixes. 3.5 is the long-term support series, maintained until
2030-04-08, and upstream vcpkg went back to it in
https://github.com/microsoft/vcpkg/pull/54897. No vcpkg release has that change
yet: the newest one, 2026.10.16, has 3.6.5.

Drop this port when the pinned vcpkg release has OpenSSL 3.5.10 or a later
3.5.x. The builder stops and says so as soon as vcpkg's own is no longer 3.6
(`opensslPortDrift` in `packages/vcpkg/scripts/tasks.js`). Until then an OpenSSL
security release has to be brought in here: copy `ports/openssl` from upstream
over this folder and update the commit and the version above.
