# OpenToonz v1.8.0 built from source (doc/how_to_build_linux.md) on ubuntu:24.04, plus AnimationUnlimited.
# Build from the repo root:
#   docker buildx build --platform linux/arm64 --load -f docker/opentoonz/Dockerfile -t animationunlimited-render:0.1 .

FROM ubuntu:24.04 AS build
ARG OPENTOONZ_TAG=v1.8.0
ARG JOBS=6
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential git ca-certificates cmake pkg-config libboost-all-dev \
      qtbase5-dev libqt5svg5-dev qtscript5-dev qttools5-dev qttools5-dev-tools libqt5opengl5-dev \
      qtmultimedia5-dev libqt5multimedia5-plugins libqt5serialport5-dev \
      libsuperlu-dev liblz4-dev libusb-1.0-0-dev liblzo2-dev libpng-dev libjpeg-dev libglew-dev \
      freeglut3-dev libfreetype6-dev libjson-c-dev libmypaint-dev libopencv-dev libturbojpeg-dev \
      libegl1-mesa-dev libgles2-mesa-dev libglib2.0-dev liblzma-dev libgsl-dev libopenblas-dev \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${OPENTOONZ_TAG}" https://github.com/opentoonz/opentoonz /src
# The bundled libtiff carries OpenToonz-specific changes, so it is built from thirdparty/.
# Its 2013 config.guess/config.sub do not know aarch64, so they are replaced by the current ones.
RUN apt-get update && apt-get install -y --no-install-recommends automake && rm -rf /var/lib/apt/lists/* \
 && cp /usr/share/automake-*/config.guess /usr/share/automake-*/config.sub /src/thirdparty/tiff-4.0.3/config/ \
 && cd /src/thirdparty/tiff-4.0.3 && ./configure --with-pic --disable-jbig && make -j"${JOBS}"
# Qt 5.15's qt5_create_translation (lupdate targets) registers the same stamp rule once per language and
# CMake refuses it. Those targets only refresh .ts files for translators; the render host needs none of it.
RUN sed -i 's/^\( *\)qt5_create_translation(message .*/\1set(message)/' /src/toonz/sources/CMakeLists.txt
RUN mkdir /src/toonz/build && cd /src/toonz/build && cmake ../sources -DCMAKE_INSTALL_PREFIX=/opt/opentoonz
RUN cd /src/toonz/build && make -j"${JOBS}"
RUN cd /src/toonz/build && make install

FROM build AS inspect
