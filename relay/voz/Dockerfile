# orq-voz: imagen para placas NVIDIA Jetson (L4T R36, CUDA 12.6) con whisper.cpp en CUDA,
# detrás de un supervisor en Bun que carga el modelo al primer pedido y lo suelta sin uso.
#
# NVIDIA no publica una imagen l4t-cuda «devel» para 12.6, así que se parte de Ubuntu 22.04 (la
# base de L4T R36) con el repositorio de paquetes de Jetson. El runtime nvidia del host monta el
# driver (libcuda) cuando NVIDIA_VISIBLE_DEVICES está puesta; sin ella falta libcuda.so.1.
# Orientativo, en una placa ARM con 8 GB compartidos: compilar tarda ~25 min con -j3 (~1,5 GB de RAM).
#
# Para otra GPU NVIDIA (x86_64 o ARM con driver estándar): cambia la imagen base a
# nvidia/cuda:12.6.x-devel-ubuntu22.04 (y su variante runtime) y ajusta CMAKE_CUDA_ARCHITECTURES
# al compute capability de la tarjeta (por ejemplo 86 o 89; `native` requiere CMake 3.24+ y GPU
# disponible durante el build, mientras que Ubuntu 22.04 trae CMake 3.22).
# Sin GPU: parte de ubuntu:22.04 sin paquetes CUDA, compila con -DGGML_CUDA=0 (whisper.cpp en CPU)
# y quita `runtime: nvidia` en docker-compose.yml.

ARG WHISPER_TAG=v1.9.6

FROM ubuntu:22.04 AS jetson-cuda
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates gnupg curl \
 && curl -fsSL https://repo.download.nvidia.com/jetson/jetson-ota-public.asc | gpg --dearmor -o /usr/share/keyrings/jetson.gpg \
 && echo "deb [signed-by=/usr/share/keyrings/jetson.gpg] https://repo.download.nvidia.com/jetson/common r36.4 main" > /etc/apt/sources.list.d/jetson.list \
 && rm -rf /var/lib/apt/lists/*

FROM jetson-cuda AS build
ARG WHISPER_TAG
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential \
    cuda-nvcc-12-6 cuda-cudart-dev-12-6 libcublas-dev-12-6 cuda-driver-dev-12-6 && rm -rf /var/lib/apt/lists/*
ENV PATH=/usr/local/cuda-12.6/bin:$PATH
RUN git clone --depth 1 --branch ${WHISPER_TAG} https://github.com/ggml-org/whisper.cpp /src
WORKDIR /src
# Arquitectura CUDA 87 (sm_87, placas Jetson con L4T R36). Compilar una sola arquitectura ahorra la mitad de tiempo.
RUN cmake -B build -DGGML_CUDA=1 -DCMAKE_CUDA_ARCHITECTURES=87 -DCMAKE_BUILD_TYPE=Release \
      -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF \
 && cmake --build build -j3 --target whisper-server whisper-cli

FROM jetson-cuda
# ffmpeg: whisper-server --convert lo usa para pasar a WAV el webm/opus que graba el teléfono.
RUN apt-get update && apt-get install -y --no-install-recommends cuda-cudart-12-6 libcublas-12-6 libgomp1 ffmpeg \
 && rm -rf /var/lib/apt/lists/*
COPY --from=oven/bun:1.4.5-slim /usr/local/bin/bun /usr/local/bin/bun
COPY --from=build /src/build/bin/whisper-server /src/build/bin/whisper-cli /usr/local/bin/
COPY supervisor.ts /app/supervisor.ts
ENV LD_LIBRARY_PATH=/usr/local/cuda-12.6/lib64 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    PORT=8080 \
    VOZ_MODELO=/models/ggml-large-v3-turbo-q5_0.bin \
    VOZ_INACTIVO_MIN=10
# Sin root. El runtime nvidia de Jetson monta los /dev/nvhost-* y /dev/nvmap accesibles a cualquiera.
RUN useradd --uid 1000 --create-home voz
USER voz
WORKDIR /app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["bun", "-e", "fetch('http://127.0.0.1:8080/health').then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["bun", "/app/supervisor.ts"]
