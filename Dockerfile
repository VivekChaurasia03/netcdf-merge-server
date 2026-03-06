# Stage 1: Build
FROM rust:1.85-bookworm AS builder

RUN apt-get update && apt-get install -y \
    make \
    g++ \
    m4 \
    pkg-config \
    zlib1g-dev \
    libssl-dev \
    libcurl4-openssl-dev \
    curl \
    git \
    && rm -rf /var/lib/apt/lists/*

# HDF5 build requires CMake >= 3.26; bookworm only ships 3.25.1
RUN curl -fsSL https://github.com/Kitware/CMake/releases/download/v3.28.3/cmake-3.28.3-linux-x86_64.tar.gz \
    | tar xz -C /usr/local --strip-components=1

WORKDIR /app
COPY Cargo.toml Cargo.lock ./

# Build dependencies first with a dummy main — this layer is cached as long as
# Cargo.toml/Cargo.lock don't change, so deps never recompile on src-only changes.
ENV CARGO_BUILD_JOBS=2
RUN mkdir src && echo 'fn main(){}' > src/main.rs && \
    cargo build --release && \
    rm -f target/release/deps/netcdf_merge_server*

# Copy real source and rebuild — only your code compiles, not the deps.
COPY src/ src/
RUN cargo build --release

# Stage 2: Runtime (minimal image)
FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y ca-certificates && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=builder /app/target/release/netcdf-merge-server .
COPY static/ static/
COPY Rocket.toml .

EXPOSE 10000

CMD ["./netcdf-merge-server"]
