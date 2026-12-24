FROM nimlang/nim:2.2.4-alpine@sha256:47a9afd5e2d02f6a48fa13235462cb7356c4a04f7705689829f15b29d3fd8c4b AS build

RUN apk add --no-cache git libsass-dev sassc openssl-dev pcre-dev

WORKDIR /src
RUN git clone --depth 1 https://github.com/zedeus/nitter.git .

RUN nimble build -y -d:release -d:nimPreviewHashRef && \
    nimble scss && \
    strip nitter

FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache libsass openssl pcre
COPY --from=build /src/nitter /usr/local/bin/nitter
COPY --from=build /src/public /public
WORKDIR /
EXPOSE 8080
CMD ["/usr/local/bin/nitter"]
