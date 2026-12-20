FROM rust:1.100.1-slim-trixie AS channel-service-chef

RUN cargo install cargo-chef --locked --version 0.1.77

WORKDIR /src

FROM channel-service-chef AS channel-service-planner

COPY Cargo.toml Cargo.lock rust-toolchain.toml ./
COPY apps/channel-service apps/channel-service
COPY apps/zumi-api apps/zumi-api
COPY lib/keycloak-auth lib/keycloak-auth
COPY lib/telemetry lib/telemetry

RUN cargo chef prepare --recipe-path recipe.json

FROM channel-service-chef AS channel-service-build

COPY --from=channel-service-planner /src/recipe.json recipe.json

RUN cargo chef cook --release --locked --package channel-service --recipe-path recipe.json

COPY Cargo.toml Cargo.lock rust-toolchain.toml ./
COPY apps/channel-service apps/channel-service
COPY apps/zumi-api apps/zumi-api
COPY lib/keycloak-auth lib/keycloak-auth
COPY lib/telemetry lib/telemetry

RUN cargo build --release --locked --package channel-service --bin channel-service

FROM gcr.io/distroless/cc-debian13:nonroot AS channel-service

ENV CHANNEL_SERVICE_APP__HOST=0.0.0.0 \
    CHANNEL_SERVICE_APP__PORT=8000

WORKDIR /app

COPY --from=channel-service-build /src/target/release/channel-service /app/channel-service

COPY apps/channel-service/config.toml /app/config.toml

USER nonroot:nonroot

EXPOSE 8000

ENTRYPOINT ["/app/channel-service"]
