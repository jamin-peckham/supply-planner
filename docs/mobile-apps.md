# Design spike: Android and iPhone apps

Status: proposal (December 2026). Nothing here is built yet.

## TL;DR

Ship an **installable PWA first**, not a store app. It reuses the whole existing frontend, gets home-screen install, offline reading and push notifications on both platforms, and needs no app store accounts or reviews. The hard part isn't the app at all: it's **getting phones to the server over HTTPS from outside the house, and knowing who each person is**. That work is needed by every option, so it comes first. A **Capacitor** wrapper stays in reserve for later if the PWA hits a real wall. React Native, Flutter and fully native apps aren't worth it for this app.

Rough total for the recommended path: **about 2.5 to 3 weeks of focused work** (phases 0 to 3 below), with each phase useful on its own.

**If the server is already public over HTTPS behind a forward-auth proxy** (see [Behind a forward-auth proxy](#behind-a-forward-auth-proxy)), most of the hosting work is done and the app gets a real identity for free: the main remaining question is how guests who don't have a proxy account join a trip.

## Where the app is today

| Area | Today | Why it matters for phones |
| --- | --- | --- |
| Transport | Container serves plain HTTP on port 8085 (Portainer stack, single uvicorn worker); it can be published over HTTPS by a reverse proxy in front. | Service workers, install, push and native-app networking all require **HTTPS**. iOS (App Transport Security) and Android (cleartext off by default) block plain HTTP for native apps too. |
| Reachability | LAN only, or public through a reverse proxy, depending on the install. | Friends joining a trip usually aren't on the home network; if public, see Identity and Authorization below. |
| Identity | The **I am** picker, saved in `localStorage` (`supply-planner:currentUserId`). No passwords; README says "meant for a trusted network". | Anyone who can reach the server can be anyone. That's fine on a LAN, not on the internet. |
| Authorization | None. REST (`/api/*`) is fully open; every user sees every trip and the whole library. | Exposing the server publicly without auth would hand the data (and delete buttons) to anyone who finds it. |
| Joining a trip | Someone already in the app adds the user as a member (sidebar **+**, `POST /trips/{id}/members/{user_id}`). The new person must already exist as a User. | No way for an outsider to get themselves in. This is the "join reliably" problem. |
| MCP | `/mcp`, optional single shared `MCP_TOKEN`. | One token for everyone, and actions aren't tied to a person. |
| Deep links | Hash routes like `#/trip/<id>` already open a trip. | Good base for links and QR codes. |
| Live updates | Polling `/api/revision` every 3 s (15 s idle, paused when hidden). | Fine in the foreground. Phones need push for anything while the app is closed. |
| PWA bits | No manifest, no service worker, no icons. | All new, but small. |

## The options

| | Installable PWA | Capacitor wrapper | React Native / Flutter | Fully native (Swift + Kotlin) |
| --- | --- | --- | --- | --- |
| **What it is** | Today's web app plus a manifest, service worker and push. | Today's web app inside a native WebView shell, plus native plugins. | A second frontend, rewritten in RN or Flutter, talking to the same REST API. | Two more frontends, one per platform. |
| **Initial effort** | ~1 to 2 weeks (incl. push) | PWA work + ~1 to 2 weeks for the shell, plugins, signing, store listings | ~2 to 3 months to reach parity with the web UI (drag and drop board, filters, meals, notes, set editor...) | ~4 to 6 months for two apps |
| **Ongoing maintenance** | Same codebase as the web app. Ship by publishing the Docker image as today. | Same UI code, plus a native project to keep on current SDKs (Capacitor 8 is current; 9 is in alpha), yearly Xcode/Android target bumps, store resubmits. | Every feature built twice (web + mobile). Breaks the "one PR per feature" rhythm. | Every feature built three times. |
| **Store / review** | None. | App Store review (guideline 4.2 "minimum functionality" rejects thin website wrappers; 2.1 needs a working demo server for reviewers). Play needs 12 testers for 14 days for a new personal account before production. Or skip stores: TestFlight / sideloaded APK (see below). | Same store requirements as Capacitor, but passes 4.2 easily. | Same. |
| **Cost** | $0 | Apple Developer Program $99/yr if iPhones are involved; Google Play $25 once, or a free limited-distribution account for up to 50 devices. | Same. | Same. |
| **Offline** | App shell + last-viewed trips readable offline (Cache Storage / IndexedDB). Queued writes replay when the app is next opened. No Background Sync on iOS. | Same as PWA, plus native storage and network-change events. | Full control; you build it. | Full control; you build it. |
| **Push** | Android: yes. iPhone: yes since iOS 16.4, **only once added to the Home Screen**, permission asked from a tap. Badges supported. | Native push via APNs + FCM (needs a Firebase project and an APNs key). Works without "install to home screen" steps. | Native APNs + FCM. | Native APNs + FCM. |
| **Joining by link / QR** | Easiest of all: the link *is* the app. Camera app opens it in the browser. | Needs custom URL scheme or universal/app links (see "Self-hosting gotcha" below). | Same as Capacitor. | Same as Capacitor. |
| **Install friction** | iPhone: Share, then Add to Home Screen (no install prompt on iOS; iOS 26 lets any site be added as a web app). Android: Chrome offers an install prompt. | Store install (or TestFlight / APK). | Store install. | Store install. |

### Getting a store app onto family phones without the public stores

- **iPhone:** TestFlight with a public link (up to 10,000 external testers; the first build goes through a light beta review; **each build expires after 90 days**, so it needs a rebuild at least quarterly). Requires the $99/yr developer account. Ad hoc builds (100 devices per year, UDIDs collected by hand) are worse.
- **Android:** sideloading an APK still works, but Google's **developer verification** starts on 30 Sept 2026 in Indonesia, Singapore and Thailand and goes **global in 2027**. A free **limited distribution** account (no ID, up to 50 devices) covers a family and friends. ADB installs and an "advanced flow" for unverified apps remain.

So a store app is doable for a small group, but it adds an account, a signing setup and a recurring rebuild chore that the PWA simply doesn't have.

## The real problem: reaching the server and knowing who you are

### 1. HTTPS and remote access to a home server

Everything mobile needs a trusted HTTPS origin. Options, best fit first:

| Option | How joiners experience it | Notes |
| --- | --- | --- |
| **Cloudflare Tunnel** (`cloudflared` container in the same stack) to e.g. `planner.<your-domain>` | Just a normal link. Nothing to install. | No port forwarding, free, valid cert. Requires a domain on Cloudflare. **Only safe after phase 1 (auth)**, because it makes the server public. Cloudflare Access can add a login wall in front as a stopgap. |
| **Reverse proxy** (Caddy or Traefik) with Let's Encrypt + router port forward | Normal link. | Same exposure caveat. More moving parts (dynamic DNS, port 443 open). |
| **Tailscale** (free Personal plan: up to 6 users) with `tailscale serve` for HTTPS | Every joiner must install Tailscale and accept an invite first. | Private, nothing public. Fine for the household; too much friction for "a friend joining one camping trip". Tailscale Funnel makes it public instead, same caveat as Cloudflare. |
| LAN only, self-signed cert | Breaks: phones won't trust it, and PWAs/push won't work. | Not viable. |

Recommendation: **Cloudflare Tunnel** (or Caddy if you'd rather not depend on Cloudflare), turned on **after** auth lands. Add a `PUBLIC_URL` setting so the server knows its own external address for invite links and QR codes. The app also needs `--proxy-headers` (already set in the Dockerfile) so it sees `https`.

If the server is already public over HTTPS behind a login proxy, transport and remote access are settled. See [Behind a forward-auth proxy](#behind-a-forward-auth-proxy) for what that changes.

### 2. Identity and auth (for installs without an auth proxy)

*Behind a forward-auth proxy, the proxy already covers most of this; see the next section. The design below is the general version, and the guest-access part of it is still relevant.*

Goal: no passwords to remember, no email server required, but a person on the internet can't impersonate someone or wander into other trips.

- **Device sessions.** When someone joins (below), the server creates a random session token, stores only its hash on the `User`, and hands the token to the device: an `HttpOnly; Secure; SameSite=Lax` cookie for the web/PWA, or a bearer token kept in secure storage for a native wrapper. The **I am** picker goes away for signed-in devices; "Sign out" and "Devices" (list and revoke) go on the user's menu.
- **Invite links do double duty as sign-in.** There are two kinds of link, both single-purpose and expiring:
  - **Trip invite:** `https://planner.example.com/join/<code>` adds the person to that trip. The landing page asks "Who are you?": pick an existing user the inviter pre-selected, or type a name to create a new user. Then it issues the device session and opens `#/trip/<id>`. A code can be single-use (for one person) or multi-use with an expiry (for "anyone in the group chat").
  - **Sign-in link for an existing user:** for a new phone or a cleared browser. Any signed-in household member (or the user from another device) generates it; it's shown as a QR code so you can scan it from the laptop screen. Optional email delivery later if SMTP is configured.
- **QR codes.** The invite dialog shows the link as a QR code (generated client-side, no service needed) with Copy and Share buttons (`navigator.share` opens the phone's share sheet). Scanning with the phone camera opens the link in the browser, which is exactly where a PWA wants to be. Short human-readable codes (e.g. `TENT-4821`) are a fallback for reading out loud.
- **Two roles, to start.** **Household** users (today's users) see the library and all trips. **Guests** (created through a trip invite) see only trips they're members of, can edit items on those trips, and can't edit or delete library objects. That covers "a friend joins our trip" without exposing everything. The first user, or anyone listed in an `ADMIN_USERS` setting, can manage roles. Existing data migrates as all-household, so nothing changes for current users.
- **Bootstrapping.** On first start with no sessions anywhere, the server prints a one-time admin sign-in link to the container log (like many self-hosted apps do). A `TRUST_LAN=true` setting can keep today's no-login behaviour for requests from private IP ranges, so the home LAN keeps working exactly as now during the transition.
- **REST and MCP.** REST endpoints check the session and the role. `MCP_TOKEN` is kept for backward compatibility, but users can also mint **personal MCP tokens**, so agent edits are attributed to a person and respect guest scope.

### 3. Server URL discovery for apps

- **PWA:** nothing to discover. The invite link carries the origin, and the installed app remembers it.
- **Native wrapper (if we ever build one):** first launch shows "Scan an invite QR or paste a link". The invite URL contains the server address, so scanning it both finds the server and signs you in. Manual "enter server URL" stays as a fallback. mDNS/Bonjour discovery only helps on the LAN and isn't worth building.
- **Self-hosting gotcha for native deep links:** iOS universal links and Android app links require the domain to be baked into the app at build time and a verification file hosted on that domain. That works for one known server (yours), not for arbitrary self-hosters. A custom scheme (`supplyplanner://join?...`) works anywhere, and the `/join/<code>` web page can offer "Open in app" with a fallback to the web flow. Another point in favour of the PWA.

## Behind a forward-auth proxy

Many self-hosters put apps behind a forward-auth proxy: the reverse proxy asks an auth server whether each request is signed in and sends people to its login page if not. Nothing reaches the app without that login, so the open API is not exposed. This changes the plan in four ways.

**1. Real identity almost for free.** On a successful check, the auth server typically gives the proxy identity headers such as `Remote-User`, `Remote-Name`, `Remote-Email` and `Remote-Groups` (names vary by product; make them configurable), which the proxy can pass to the app. The app can:

- Map the proxy's user to a Supply Planner user (by email, or a stored `auth_username` on `User`) and pick **I am** automatically, creating the user on first visit. The picker stays only for installs without a proxy.
- Use groups for roles, e.g. members of `supply-household` are household and everyone else is a guest.
- Trust these headers only from the proxy's address (a `TRUSTED_PROXY` setting); the proxy must overwrite any client-supplied copies, and trusting a whole Docker network isn't safe.

This is about 2 to 3 days, much less than building our own sessions.

**2. Guests are the open problem.** Many auth proxies have no self-signup or invite links: an admin adds each user. And a path bypass usually can't depend on who you are, so the app can't let "just invited people" through on the same hostname. Options:

| Option | How a friend joins | Work | Trade-off |
| --- | --- | --- | --- |
| **A. Everyone gets a proxy account** | The admin creates their account, then sends a trip link or QR. They log in and the app adds them to the trip (a `/join/<code>` link still does the "add me to this trip" part). | Smallest: identity mapping + invite links that add the signed-in user. | Admin work per guest, and every guest has an account on the auth server (scope them to the planner hostname only). |
| **B. Separate guest hostname** | e.g. `trips.<domain>` that bypasses the auth proxy, where the app itself enforces invite-code sessions and the guest role (section 2 above). Household keeps using the protected host. | Adds the session/invite work from section 2 (~5 to 7 days). | No accounts to create; the app's own auth becomes internet-facing, so it needs the hardening in phase 2. |
| C. Bypass the proxy only for `/join/*` | Doesn't work on its own: the rest of the app would still demand the proxy login. | | |

Recommendation: **start with A**, which is cheap and keeps all public traffic behind the proxy. Move to B only if guests become frequent enough that creating accounts is a chore.

**3. PWA install and use behind a login proxy.** Things to handle in phase 0:

- Browsers fetch the web app manifest **without cookies** by default, so behind a login it gets redirected and install fails. Either add `crossorigin="use-credentials"` to the manifest `<link>`, or add a proxy bypass rule for just the manifest and icons (harmless static files).
- An iPhone home-screen app has its **own cookie jar**, separate from Safari: people sign in to the proxy once more inside the installed app. Use the proxy's "remember me" with a long duration so it doesn't nag. If the login page lives on another hostname, iOS can open it in an in-app browser sheet from a standalone app; test early that the login cookie lands where the app can use it.
- When the proxy session expires mid-use, API calls get redirected to the login page instead of returning JSON. `api.js` should detect that and reload the page into the login flow, not show an error toast. The service worker should never cache a login page as the app shell.
- Push notifications are delivered by Apple/Google straight to the phone, so the proxy doesn't get in the way.

**4. MCP and a future native app.** `/mcp` clients send a bearer token, not a proxy session cookie, so remote agents only work if the proxy bypasses `/mcp` (the app's own `MCP_TOKEN` then guards it). Worth checking. A native Capacitor app (phase 4) would do best with **OpenID Connect** (authorization code + PKCE; most auth servers can act as a provider) and the app accepting those tokens on a bypassed `/api`. That's more work than the PWA path, another reason to hold phase 4 back.

## Offline and push, concretely (PWA)

- **Offline:** cache the app shell (`/`, `/static/*`) with a versioned service worker, and keep the last fetched library and open trips in IndexedDB so a trip is readable at a campsite with no signal. Writes made offline are queued and replayed when the app comes back (most endpoints are small, targeted operations like "set this contribution to packed", so replaying in order is safe). Show an "Offline, N changes waiting" badge. iOS has no Background Sync, so the queue flushes when the app is next opened.
- **Push:** standard Web Push with VAPID keys generated on first start and stored in the data volume (`pywebpush` on the server, no third-party push service). Subscriptions are stored per device session. Users opt in per trip from a bell button; on iPhone the button explains Add to Home Screen first. Candidate notifications, each user-toggleable:
  - you were added to a trip, or a guest joined yours
  - something was assigned to you
  - trip starts tomorrow and there are unclaimed items or things you haven't packed
  - a supply you own was flagged running low (restock)
- Polling stays for the foreground; push replaces nothing there.

## MCP tools (per the project rule)

New features in this plan come with MCP tools:

- `create_invite(trip, role, single_use, expires_in)` returns the link and code; `list_invites`, `revoke_invite`.
- `list_trip_members` extended with role and last-seen; `set_user_role`.
- `send_trip_notification(trip, message, to)` lets an agent nudge people ("3 items still unclaimed for Saturday").
- Personal tokens scope MCP to what that user may see; tests in `tests/test_mcp.py` cover guest scope.

## Phased plan

| Phase | What | Rough effort | Useful on its own? |
| --- | --- | --- | --- |
| **0. PWA basics** | Manifest, icons, service worker for the app shell, standalone display, safe-area CSS for notches, an "Install on your phone" help page. Works on the existing public HTTPS address now; includes the login-proxy items (manifest credentials, session-expiry handling). | 3 to 4 days | Yes: home-screen app for the household. |
| **1. Identity and joining** | Behind a forward-auth proxy (option A): read the trusted `Remote-*` headers, map them to users, auto **I am**, roles from groups, guest scoping in services/REST/MCP, `/join/<code>` links with QR and share that add the signed-in user to a trip, MCP invite tools and tests. | 4 to 6 days | Yes: people land in the right trip as themselves. |
| **1b. (Later, if needed) App-level guest sessions** | Option B: guest hostname, device sessions, sign-in links, Devices list, `TRUST_LAN`, admin bootstrap. Also what any install without an auth proxy would need. | 5 to 7 days | Only if creating proxy accounts for guests becomes a chore, or the install has no auth proxy. |
| **2. Harden the public address** | `PUBLIC_URL` setting, security pass (CSRF on cookie auth, rate-limit join codes), README runbook for HTTPS hosting. | ~1 day | Yes. |
| **3. Offline and push** | IndexedDB cache of trips, offline write queue, VAPID push, notification settings, MCP `send_trip_notification`. | 5 to 8 days | Yes. |
| **4. (Only if needed) Capacitor shell** | Wrap the same frontend, native push via APNs/FCM, custom scheme + "scan invite" first run, TestFlight + limited-distribution APK. | 1 to 2 weeks, plus $99/yr and a rebuild every 90 days for TestFlight | Only if the PWA falls short, e.g. iPhone users won't do Add to Home Screen, or push proves unreliable. |

Phases 0 to 3 come to roughly **2.5 to 3 weeks**. Where an auth proxy already keeps strangers out, phase 0 (the installable app) can go first; phase 1 is what makes joining reliable.

## Open questions

1. Can the reverse proxy in front pass identity headers to the app, and is `/mcp` bypassed so remote agents can connect?
2. Should guests be able to see and add from the library (read-only), or only items already on their trip?
3. Is "no email, links and QR codes only" acceptable for sign-in recovery?
4. Who's the expected crowd: just the household, or regularly friends/other families? That decides whether guest roles are phase 1 or can wait.
5. For guests: is creating a proxy account per guest OK (option A), or would you rather they never need one (option B)?

## Sources

- iOS PWA capabilities (web push since 16.4 for Home Screen apps, Declarative Web Push in 18.4, no install prompt, no Background Sync, iOS 26 "any site as web app"): [firt.dev iOS PWA notes](https://firt.dev/notes/pwa-ios/)
- Google Play 12 testers / 14 days for new personal accounts: [Play Console Help](https://support.google.com/googleplay/android-developer/answer/14151465?hl=en)
- Android developer verification timeline, limited distribution accounts, ADB and advanced flow: [Android Developer Console Help](https://support.google.com/android-developer-console/answer/16561738)
- App Store guidelines that hit WebView wrappers (4.2, 2.1 demo accounts, 4.5.4 push): [MobiLoud summary](https://www.mobiloud.com/blog/app-store-review-guidelines-webview-wrapper), [Apple App Review Guidelines](https://developer.apple.com/support/downloads/terms/app-review-guidelines/App-Review-Guidelines-English-UK.pdf)
- TestFlight limits and 90-day build expiry: [App Store Connect Help](https://developer.apple.com/help/app-store-connect/test-a-beta-version/overview-of-testflight/)
- Capacitor 9 in alpha, 7 and 8 current: [Ionic blog](https://ionic.io/blog/capacitor-9-starts-here)
- Tailscale free Personal plan now 6 users: [Tailscale pricing update, April 2026](https://tailscale.com/blog/pricing-v4)

