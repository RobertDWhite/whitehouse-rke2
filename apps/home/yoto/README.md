# Yoto Hub

Manages the family's Yoto players and Make Your Own (MYO) cards at <https://yoto.internal.white.fm> (internal only). It talks to the official Yoto API at api.yotoplay.com.

- **Players**: battery, what's playing, volume, pause/resume/stop, sleep timer, nightlight colour, and every player setting (day/night max volume, day/night times, brightness, nightlight colours, Bluetooth and more).
- **Library**: browse MYO playlists; rename, reorder and remove chapters; pick chapter icons from Yoto's icon set or upload your own; add tracks by uploading audio (Yoto transcodes and hosts it) or by streaming URL; delete cards; manage library groups.
- **Podcasts**: the reason this exists. Yoto's own podcast cards show only the latest handful of episodes. Here, every episode a feed has ever listed is kept and split into playlists ("volumes") of up to 100 episodes, oldest first. An optional rolling "Latest" card shows the newest N, newest first. Each podcast's cards go into a Yoto library group. Feeds are checked every 6 hours, and changed cards are rewritten in place, so linked physical cards keep working.

## How podcast audio reaches the players

Each episode gets a short, stable URL, `https://yoto.white.fm/m/<token>.mp3`, and the cards are written as Yoto streaming tracks pointing at it. Publishers (Captivate, for example) serve episodes through tracking redirects with long signed query strings, and Yoto players can fail on links like that. The players only ever see the short URL.

- **Save a copy** (`cache`, the default): episodes are downloaded to the PVC two at a time and served from disk with Range support. Nat Theo is 194 episodes and about 3.5 GB.
- **Stream** (`stream`): the request is proxied to the publisher on demand. Nothing is stored.

`yoto.white.fm` is public through the Cloudflare tunnel, so podcast cards also play away from home. Only `GET`/`HEAD /m/…` is routed there (`52-httproute-public.yaml`); every other path returns 404. Tokens are 12 random URL-safe characters, and the endpoint serves only episodes of podcasts added here. At home, Technitium's `*.white.fm` wildcard resolves the name straight to Envoy, so audio doesn't leave the LAN. The UI and API stay on `yoto.internal.white.fm`.

DNS is a proxied CNAME, `yoto.white.fm` → `<tunnel>.cfargotunnel.com`, created with the Cloudflare API token in 1Password ("cloudflare api", RKE2 vault). The tunnel ingress entry is in `platform/networking/cloudflared/cloudflared-config.sops.yaml`. cloudflared has no config reloader, so restart it after changing that file.

**Split by season** (per podcast) gives one card per season instead, named like "Autumn 2025", with that season's first episode artwork as the card cover and chapter icon. Seasons come from `itunes:season`/`podcast:season` tags when the feed has them, otherwise from a title prefix before `:` ("Autumn: Chapter 1 - …"). The prefix is taken as contiguous runs, so the next year's "Autumn" gets its own card. Episodes without a prefix join the season they were published in. A season with more than 100 episodes is split into parts. If no believable seasons are found, cards are split by episode count instead.

**Custom sections** (per podcast) group episodes by title rules, one per line as `pattern => card name`. The first match wins, `*` matches everything, and names can use `{year}` or `{school_year}` (Aug–Jul, e.g. `2025–26`). Sections don't have to be contiguous, so a series interrupted by a holiday special stays on one card. Cards are ordered by their first episode. Tiny Theologians uses:

```
^Jesse Tree => Jesse Tree {year}
^Day \d+:|Easter => Holy Week {year}
* => A–Z {school_year}
```

The podcast page previews the resulting cards before you save. In season and section modes, chapters are numbered within each card. A card's art is the image most of its episodes use, preferring anything over the show's default logo.

Volumes are cut from the oldest end, so a new episode only changes the last volume and the Latest card. Changing "episodes per card" re-cuts every volume. A card's ID stays the same, but its contents shift.

## Yoto sign-in

The Yoto developer app is a public PKCE client. Its client ID is in 1Password ("yoto api", Agent Access vault) and in `21-secret.sops.yaml`. Its allowed callback URL is `https://yoto.internal.white.fm/auth/callback`; Yoto refuses device-code sign-in for third-party clients. Sign in once from the Account tab. Refresh tokens are single-use and rotate on every refresh. The latest one lives in SQLite on the PVC, so losing the PVC means signing in again (and the podcast → card mapping is lost too).

Scopes: the `view` and `manage` pairs for content, library and devices, plus `user:icons:manage`, `family:view`, `family:devices:control`, `offline_access`, `profile` and `openid`. Each endpoint checks its exact scope, and a `manage` scope does not satisfy a `view` check, so both are requested.

Player control (live status, volume, pause, nightlight) goes over Yoto's MQTT broker (AWS IoT, WSS on 443) with the user's access token. Settings changes use the REST config endpoint.

## Layout

- `app/yoto_hub/`: FastAPI app. `yoto.py` is the API client (OAuth, REST, MQTT), `feeds.py` parses RSS (including RFC 5005 paged feeds), `sync.py` plans and writes the cards, `media.py` serves and caches episode audio, and `static/` holds the single-page UI (plain JS, no build).
- `app/tests/`: `python -m pytest app/tests`.
- The API docs are served by the app at `/api/docs`.

## Building

```sh
docker buildx build --builder <k8s builder> --platform linux/amd64 \
  --output "type=image,name=registry.registry.svc.cluster.local:5000/yoto-hub:<ver>,push=true,registry.insecure=true" app
```

Then pin `newTag` and `digest` in `kustomization.yaml`. Get the digest with `curl -sI -H 'Accept: application/vnd.oci.image.index.v1+json' https://registry.internal.white.fm/v2/yoto-hub/manifests/<ver>`.

## Limits worth knowing

- Yoto states 100 tracks per MYO card. Volumes are capped at 100.
- Streaming tracks only play on players, not in the Yoto phone app.
- Yoto documents no rate limits ("fair use"). Card writes are skipped when the content hash hasn't changed.
