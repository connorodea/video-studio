# OpenToonz v1.8.0 built from source (doc/how_to_build_linux.md) on ubuntu:24.04, plus FilmFusion's animation
# package (video_studio.animation) without the rest of FilmFusion. Build from the FilmFusion repo root:
#   docker buildx build --platform linux/arm64 --load -f services/animation/docker/opentoonz/Dockerfile \
#     -t animationunlimited-render:0.3 .
# or `docker compose -f compose.animation.yaml build render`.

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

# Local models for animationunlimited.layers: U2-Net (figure matte, Apache-2.0, the rembg release weights) and
# Depth-Anything-V2-Small (depth, Apache-2.0, onnx-community export). Checked by sha256, no network at render time.
FROM ubuntu:24.04 AS models
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
RUN mkdir /models && cd /models \
 && curl -fsSL -o u2net.onnx https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx \
 && curl -fsSL -o depth_anything_v2_small.onnx https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx \
 && printf '%s\n' '8d10d2f3bb75ae3b6d527c77944fc5e7dcd94b29809d47a739a7a728a912b491  u2net.onnx' \
      'afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c  depth_anything_v2_small.onnx' | sha256sum -c -

FROM ubuntu:24.04 AS runtime
ENV DEBIAN_FRONTEND=noninteractive
# Runtime libraries of OpenToonz/tcomposer (found with ldd on the build stage), a virtual X server with
# software OpenGL for the Qt GUI program, ffmpeg and fonts for the AnimationUnlimited side.
RUN apt-get update && apt-get install -y --no-install-recommends \
      xvfb xauth libgl1-mesa-dri libegl1 libglx-mesa0 fonts-liberation fonts-dejavu-core ffmpeg \
      python3 python3-venv ca-certificates \
      libqt5core5t64 libqt5gui5t64 libqt5network5t64 libqt5opengl5t64 libqt5printsupport5t64 \
      libqt5script5 libqt5serialport5 libqt5svg5 libqt5widgets5t64 libqt5xml5t64 libqt5multimedia5 \
      libqt5multimedia5-plugins libglew2.2 libglu1-mesa libglut3.12 libjson-c5 liblz4-1 liblzo2-2 \
      libmypaint-1.5-1 libsuperlu6 libturbojpeg libusb-1.0-0 libopenblas0-pthread libgslcblas0 \
      libpng16-16t64 libjpeg-turbo8 libfreetype6 libtiff6 \
      libopencv-core406t64 libopencv-imgproc406t64 libopencv-imgcodecs406t64 libopencv-videoio406t64 \
      libopencv-calib3d406t64 libopencv-features2d406t64 libopencv-flann406t64 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/opentoonz /opt/opentoonz
COPY --from=models /models /opt/au/models
ENV HOME=/root \
    LD_LIBRARY_PATH=/opt/opentoonz/lib/opentoonz \
    OPENTOONZ_BIN=/opt/opentoonz/bin/OpenToonz \
    OPENTOONZ_TCOMPOSER=/opt/opentoonz/bin/tcomposer \
    OPENTOONZ_STUFF=/root/.config/OpenToonz/stuff \
    QT_QPA_PLATFORM=xcb \
    AU_MODELS_DIR=/opt/au/models
# The "stuff" directory is OpenToonz's data root; SystemVar.ini points OpenToonz at it. Running a
# script once makes OpenToonz create the sandbox project that scripts must belong to.
RUN mkdir -p /root/.config/OpenToonz && cp -r /opt/opentoonz/share/opentoonz/stuff /root/.config/OpenToonz/ \
 && mkdir -p /root/.config/OpenToonz/stuff/projects/library /root/.config/OpenToonz/stuff/projects/fxs \
 && printf '%s\n' '[General]' \
      'OPENTOONZROOT="/root/.config/OpenToonz/stuff"' 'OpenToonzPROFILES="/root/.config/OpenToonz/stuff/profiles"' \
      'TOONZCACHEROOT="/root/.config/OpenToonz/stuff/cache"' 'TOONZCONFIG="/root/.config/OpenToonz/stuff/config"' \
      'TOONZFXPRESETS="/root/.config/OpenToonz/stuff/fxs"' 'TOONZLIBRARY="/root/.config/OpenToonz/stuff/library"' \
      'TOONZPROFILES="/root/.config/OpenToonz/stuff/profiles"' 'TOONZPROJECTS="/root/.config/OpenToonz/stuff/projects"' \
      'TOONZROOT="/root/.config/OpenToonz/stuff"' 'TOONZSTUDIOPALETTE="/root/.config/OpenToonz/stuff/studiopalette"' \
      > /root/.config/OpenToonz/SystemVar.ini \
 && echo 'print("warm-up ok");' > /tmp/warm.toonzscript \
 && { xvfb-run -a "$OPENTOONZ_BIN" /tmp/warm.toonzscript || echo "OpenToonz exit $? (script runs return 1; render.py checks the saved scene instead)"; }
# Only the animation package and the two plain FilmFusion modules it imports on the render path: the image
# does not need FilmFusion's API, database or worker dependencies.
RUN python3 -m venv /opt/au/venv && /opt/au/venv/bin/pip install --no-cache-dir \
      "pillow>=10" "openai>=3.46" "numpy>=1.26" "opencv-python-headless>=4.9" "onnxruntime>=1.18" "opentimelineio>=0.17" "pydantic>=2.9"
COPY src/video_studio/__init__.py src/video_studio/captions.py /opt/au/lib/video_studio/
COPY src/video_studio/animation /opt/au/lib/video_studio/animation
ENV PYTHONPATH=/opt/au/lib
COPY services/animation/docker/opentoonz/au-entry /usr/local/bin/au-entry
# `au` stays the command name: remote.docker_command and existing render hosts call `au render /work`.
RUN chmod +x /usr/local/bin/au-entry \
 && printf '#!/bin/sh\nexec /opt/au/venv/bin/python -m video_studio.animation "$@"\n' > /usr/local/bin/au \
 && chmod +x /usr/local/bin/au && au --help >/dev/null
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/au-entry"]
CMD ["au", "--help"]
