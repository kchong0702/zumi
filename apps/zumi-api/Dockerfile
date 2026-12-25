FROM rust:1.100.1-slim-trixie AS zumi-api-chef

RUN cargo install cargo-chef --locked --version 0.1.77

WORKDIR /src

FROM zumi-api-chef AS zumi-api-planner

COPY Cargo.toml Cargo.lock rust-toolchain.toml ./
COPY apps/channel-service apps/channel-service
COPY apps/zumi-api apps/zumi-api
COPY lib/keycloak-auth lib/keycloak-auth
COPY lib/telemetry lib/telemetry

RUN cargo chef prepare --recipe-path recipe.json

FROM zumi-api-chef AS zumi-api-build

COPY --from=zumi-api-planner /src/recipe.json recipe.json

RUN cargo chef cook --release --locked --package zumi-api --recipe-path recipe.json

COPY Cargo.toml Cargo.lock rust-toolchain.toml ./
COPY apps/channel-service apps/channel-service
COPY apps/zumi-api apps/zumi-api
COPY lib/keycloak-auth lib/keycloak-auth
COPY lib/telemetry lib/telemetry

RUN cargo build --release --locked --package zumi-api --bin zumi-api

FROM gcr.io/distroless/cc-debian13:nonroot AS zumi-api

ENV ZUMI_API_APP__HOST=0.0.0.0 \
    ZUMI_API_APP__PORT=8000

WORKDIR /app

COPY --from=zumi-api-build /src/target/release/zumi-api /app/zumi-api

COPY apps/zumi-api/config.toml /app/config.toml

USER nonroot:nonroot

EXPOSE 8000

ENTRYPOINT ["/app/zumi-api"]
