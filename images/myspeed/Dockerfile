# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# MySpeed 1.0.9 rebuilt from the pinned upstream tag on a supported base.
#
# The published germannewsmaker/myspeed:1.0.9 image is node:18-alpine on
# Alpine 3.19, both past end of life, and upstream has not released since.
# This rebuild keeps upstream's v1.0.9 build steps but:
#   - uses node:24-alpine3.25 (Node 24 LTS) for build and runtime;
#   - resolves npm dependencies at build time within upstream's semver ranges
#     (npm install, not the 2024 lockfile), so in-range security fixes land;
#   - fixes the Ookla existence check (upstream checks bin/ookla but installs
#     bin/speedtest, so it re-downloads at every start) and installs both
#     providers in the image layer.
# Server code and data format are unchanged; /myspeed/data stays the volume.

FROM scratch AS src
# gnmyt/myspeed tag v1.0.9
ADD https://github.com/gnmyt/myspeed.git#7290a97522e5fdeca9e541bc3b6048a88ae20f9c /

FROM node:26-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS build
RUN apk add --no-cache g++ make cmake python3
WORKDIR /myspeed
COPY --from=src /package.json ./package.json
COPY --from=src /server ./server
COPY --from=src /client ./client
RUN npm install --omit=dev --no-audit --no-fund \
    && cd client && npm install --no-audit --no-fund && npm run build \
    && mv /myspeed/client/build /myspeed/build \
    && rm -rf /myspeed/client /root/.npm /root/.cache

FROM node:26-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33
RUN apk add --no-cache tzdata
ENV NODE_ENV=production
ENV TZ=Etc/UTC
WORKDIR /myspeed
COPY --from=build /myspeed/build /myspeed/build
COPY --from=build /myspeed/server /myspeed/server
COPY --from=build /myspeed/node_modules /myspeed/node_modules
COPY --from=build /myspeed/package.json /myspeed/package.json
RUN node -e 'const fs=require("fs"); const p="server/util/providers/loadOokla.js"; let s=fs.readFileSync(p,"utf8"); if(!s.includes("/ookla")) throw Error("upstream layout changed"); fs.writeFileSync(p,s.replace("/ookla","/speedtest"));' \
    && node -e 'Promise.all([require("./server/util/providers/loadOokla").load(),require("./server/util/providers/loadLibre").load()]).catch(e=>{console.error(e);process.exit(1)})' \
    && test -x /myspeed/bin/speedtest && test -x /myspeed/bin/librespeed-cli \
    && /myspeed/bin/speedtest --version && /myspeed/bin/librespeed-cli --version
VOLUME ["/myspeed/data"]
EXPOSE 5216
CMD ["node", "server"]
