# 카메라 원본 업로드와 GPU 워커

웹의 데이터셋 업로드에서 카메라 보정값 `rig.json`과 `images/<채널>/<마이크로초 타임스탬프>.jpg`가 최상위에 있는 ZIP을 선택한다. 하나의 ZIP이 한 장면이다. 궤적 추정용 카메라에는 연속 프레임이 필요하다. 입력 형식과 GPU 모델 설치 방법은 [GPU 환경 문서](../ai-server/ingest/gpu/README.md)에 있다.

Spring은 기존 업로드 ID로 내부 카메라 서비스에 원본을 전달한다. RabbitMQ의 `camera.depth`와 `camera.convert`에 작업 ID를 보관한다. 깊이 워커는 대기 중인 요청의 UniDepth 모델을 재사용하고, DROID-SLAM으로 넘어가기 전에 모델 메모리를 반환한다. 변환한 nuScenes ZIP이 준비되면 Spring이 가져와 데이터셋을 등록하고 기존 PostgreSQL 라벨링 큐에 VESPA 8class를 예약한다. 이미지와 깊이 배열은 공유 작업 볼륨에 둔다.

## Linux 또는 WSL에서 실행

Docker Compose가 있는 GPU 호스트에서 [GPU 환경 문서](../ai-server/ingest/gpu/README.md)를 따라 모델 환경을 준비한다. AI Python에 기존 AI 서비스 의존성과 카메라 변환 의존성을 설치하고 `ai-server/requirements-camera-queue.txt`를 추가한다.

1. `CAMERA_INGEST_ROOT`를 Linux의 영구 저장 경로로 지정한다. 이 디렉터리에는 입력 ZIP, 임시 깊이 파일, 결과 ZIP, 서비스 로그와 비공개 설정이 저장된다.
2. 이 경로의 `runtime.env`에 `CAMERA_AI_PYTHON`, `UNIDEPTH_PYTHON`, `DROID_PYTHON`, `DROID_SLAM_DIR`, `DROID_WEIGHTS`를 설정한다. 공백을 포함한 값은 따옴표로 감싼다.
3. 저장소에서 `bash scripts/camera-ingest-local.sh start`를 실행한다. 기본 주소는 내부 업로드 HTTP `127.0.0.1:8791`, AMQP `127.0.0.1:5673`이다. 스크립트는 전용 RabbitMQ 볼륨을 만들고 최초 실행 때 이 디렉터리의 `service.env`에 인증 정보를 생성한다.
4. 같은 호스트의 Spring 백엔드에 `CAMERA_INGEST_URL=http://127.0.0.1:8791` 및 `service.env`의 `CAMERA_INGEST_TOKEN`을 전달한다. 백엔드는 업로드·자동 라벨링 워커가 활성화돼 있어야 한다. AI 서비스의 로컬 VESPA 실행 환경도 구성해야 한다. 같은 GPU를 쓰는 AI 서비스에 `GPU_DEVICE_LOCK`을 카메라 워커와 동일한 실제 파일로 연결한다. 로컬 기동의 기본값은 `$CAMERA_INGEST_ROOT/locks/gpu.lock`이다.
5. `bash scripts/camera-ingest-local.sh status`로 확인한다. 호스트를 재시작한 뒤에는 `start`를 다시 실행한다. 종료는 `stop`을 사용한다.

컨테이너에 있는 Spring에서는 해당 컨테이너가 접근할 수 있는 게이트웨이의 사설 주소를 사용한다. `CAMERA_INGEST_BIND`로 게이트웨이가 수신할 호스트 IP를 설정할 수 있다. 기존 Docker Compose 앱에는 `compose.yml`, `compose.gpu.yml`과 함께 `compose.camera-client.yml`을 적용하면 백엔드에 URL과 토큰을 전달하고 AI 컨테이너에 같은 GPU 잠금 디렉터리를 연결한다. 이 구성은 기본 잠금 경로를 사용한다. 로컬 스크립트는 관리 웹 콘솔을 열지 않는다.

## 복구와 배치 설정

로컬 브라우저 진입점은 프론트엔드를 `VITE_UPLOAD_BACKEND=spring npm run build`로 빌드한 뒤 `CAMERA_BACKEND_PORT`를 Spring 포트로 지정하고 `bash scripts/camera-web-local.sh start`를 실행한다. 정적 파일과 `/api/` 모두 기본 `http://localhost:18460/`으로 접근한다. Linux용 Nginx 실행 파일 및 `envsubst`가 필요하다. `NGINX_BIN`과 `CAMERA_WEB_DIST`로 설치 위치를 지정할 수 있다.

같은 ID와 같은 원본을 다시 제출하면 같은 작업을 반환한다. 실패한 업로드를 명시적으로 재시도하면 같은 ID와 저장된 체크포인트를 사용한다. 다른 내용이 같은 ID로 도착하면 HTTP 409를 반환한다. 브로커가 잠시 중단돼도 수신 완료한 작업은 작업 볼륨에 남아 재전송된다. 깊이 체크포인트·최종 ZIP을 기록한 뒤 메시지를 확인 처리한다. 파일 잠금은 프로세스가 종료될 때 해제된다. `CAMERA_DEPTH_BATCH_SIZE` 기본값은 2로, 이미 대기 중인 깊이 요청을 한 번에 최대 두 개까지 처리하고 다른 모델에 GPU를 넘긴다.

AWS에서 나중에 동작시키려면 GPU 호스트에서 같은 워커와 모델 환경을 실행하고, 작업 디렉터리를 지속 가능한 스토리지에 배치한다. 서로 다른 프로세스가 같은 작업을 처리할 수 있다면 경로·파일 잠금·원자적 이름 변경을 공유해야 한다. RabbitMQ에는 AMQP URL, 내부 HTTP에는 사설 네트워크·TLS와 서비스 토큰을 사용한다. 단일 GPU용 로컬 파일 잠금은 동일 장치의 작업을 조율한다.
