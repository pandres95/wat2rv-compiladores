FROM rust:1.98.0-slim-bookworm

ARG TARGETARCH
ARG BUILD_JOBS=4
ENV PATH="/opt/xpack/bin:/opt/riscv/bin:${PATH}"
ENV WAT2RV_INSIDE_DOCKER=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates curl device-tree-compiler git \
    libboost-regex-dev libboost-system-dev python3 wabt \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) arch=x64; sha=aaaa8060c914851a3e5ee1ba82cc3d6f80972f90638a05c6e823a37557a33758 ;; \
        arm64) arch=arm64; sha=4e60e2a54c16385e4e2476d08240f857495d5a61609d97e1ee49f72875a6ec1e ;; \
        *) echo "Unsupported toolchain architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    name="xpack-riscv-none-elf-gcc-15.2.0-1-linux-$arch.tar.gz"; \
    curl -fsSL --retry 3 "https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases/download/v15.2.0-1/$name" -o /tmp/xpack.tar.gz; \
    echo "$sha  /tmp/xpack.tar.gz" | sha256sum -c -; \
    mkdir /opt/xpack; \
    tar -xzf /tmp/xpack.tar.gz --strip-components=1 -C /opt/xpack; \
    rm /tmp/xpack.tar.gz; \
    riscv-none-elf-gcc --version

RUN set -eu; \
    mkdir -p /tmp/spike/src /tmp/spike/build; \
    git -C /tmp/spike/src init -q; \
    git -C /tmp/spike/src remote add origin https://github.com/riscv-software-src/riscv-isa-sim.git; \
    git -C /tmp/spike/src fetch -q --depth 1 origin 7df94dc089650d157b48cfb2f6bf935166fc6124; \
    git -C /tmp/spike/src checkout -q --detach FETCH_HEAD; \
    git -C /tmp/spike/src submodule update --init --recursive --depth 1; \
    cd /tmp/spike/build; \
    ../src/configure --prefix=/opt/riscv; \
    make -j "$BUILD_JOBS"; \
    make install; \
    cd /; rm -rf /tmp/spike

RUN set -eu; \
    mkdir -p /tmp/pk/src /tmp/pk/build; \
    curl -fsSL --retry 3 https://codeload.github.com/riscv-software-src/riscv-pk/tar.gz/9c61d29846d8521d9487a57739330f9682d5b542 \
        | tar -xz --strip-components=1 -C /tmp/pk/src; \
    cd /tmp/pk/build; \
    ../src/configure --prefix=/opt/riscv --host=riscv-none-elf \
        --with-arch=rv32im_zicsr_zifencei --with-abi=ilp32; \
    make -j "$BUILD_JOBS"; \
    make install; \
    test -x /opt/riscv/riscv-none-elf/bin/pk; \
    cd /; rm -rf /tmp/pk

WORKDIR /work
