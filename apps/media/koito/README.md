# koito

[Koito](https://github.com/gabehf/koito) tracks listening history (top artists,
albums and tracks, activity over time) at https://koito.internal.white.fm.

Music Assistant (Home Assistant add-on) reports plays through its ListenBrainz
scrobbler with a custom base URL:

- Base URL: `https://koito.internal.white.fm/apis/listenbrainz`
- Token: the API key from Koito's settings (API Keys tab)

The first start creates the user `admin` / `changeme`; change it at first login.
Data is SQLite on the `koito-data` Longhorn volume.
