# Redis 캐시와 단일 GPU 실행 설정

2026-11-30 KST. 현재 로컬 하이브리드 앱에 적용하고 실제 Redis·RDS·CLIP GPU 추론으로 검증했다. 기존 GPU 실험 컨테이너가 종료된 뒤 AI 서버를 시작했다. Kafka/Redis Streams는 추가하지 않았다.

## 적용 위치

| 위치 | 설정 | 실제 역할 |
|---|---|---|
| `compose.hybrid.yml`의 `redis-cache` | Redis 8.2 계열, 데이터 256MiB, 컨테이너 512MiB, CPU 0.5, `allkeys-lru` | 재생성 가능한 작은 JSON·임베딩만 저장 |
| 로컬 카탈로그 API | 호스트 `127.0.0.1:16379`, TTL 15초 | 목록·상세·파일 페이지·이미지 파일 메타데이터의 RDS 반복 조회 감소 |
| CLIP 텍스트 API | 로컬 LRU 256개 → Redis TTL 24시간 → 실제 추론 | 같은 입력·모델의 결과 공유. 프로세스 재시작 후에도 Redis가 살아 있으면 재사용 |
| CLIP 이미지 추론·텍스트 miss·로컬 VESPA | 공통 FIFO GPU gate, 실행 1개, 대기 최대 8개, 대기 제한 5초 | 서로 다른 종류의 GPU 작업이 겹치지 않도록 제어 |
| 기존 RDS 작업 큐 | 유지 | 라벨링·검색 인덱싱이 `GPU_BUSY`를 받으면 `PENDING`으로 복귀 |

GPU gate는 **현재 `uvicorn --workers 1`인 AI 서비스 프로세스**를 기준으로 한다. VESPA 자식 프로세스가 실행되는 동안 부모가 gate를 보유한다. 다른 컨테이너·다른 프로세스·다른 PC의 GPU 작업까지 잠그는 기능은 아니다. 동일 GPU에 이 AI 컨테이너를 여러 개 띄우지 않는다.

Redis는 시스템 RAM을 사용한다. GPU 모델 가중치·큰 이미지·점군·업로드 원본·작업 큐·분산 잠금은 넣지 않는다. `save`와 AOF는 끄고, 재시작하면 지워져도 되는 캐시로만 사용한다. 작업과 최종 데이터는 기존 RDS/S3에 남는다. 포트는 localhost에만 연결했고 AI 컨테이너는 내부 이름 `redis-cache:6379`로 접근한다.

## 정확성·장애 처리

- 텍스트 키에는 정확한 입력, 모델/사전학습 이름, 명시적 체크포인트 revision, open_clip·torch 버전, 공통 추론 코드 SHA-256을 포함한다. 체크포인트를 교체하면 `CLIP_CACHE_MODEL_REVISION`도 바꾼다. 원문을 Redis 키나 로그에 기록하지 않는다.
- Redis 벡터는 768차원·유한값·정규화 여부를 다시 검사한다. 깨진 값은 버리고 새로 추론한다. 오류 결과를 캐시하지 않는다.
- 캐시 적중은 GPU gate를 거치지 않지만 기존 CLIP 준비 상태 검사는 유지한다. GPU 장애 중 캐시만으로 성공을 가장하지 않는다.
- 카탈로그는 업로드 커밋 후 generation을 교체한다. 진행 중이던 이전 조회가 끝나도 이전 generation에만 저장되므로 새 목록을 덮지 않는다. generation 자체가 LRU로 없어지면 새 UUID를 만든다. 외부 SQL 변경이나 캐시 무효화 실패 시 TTL 15초의 오래된 값 노출 가능성은 남는다.
- Redis 연결/읽기는 각 150ms 제한, 자동 재시도 0회, 오류 후 2초간 원본 경로를 사용한다. 캐시 장애가 DB나 GPU에 부하를 옮길 수 있다는 한계는 남는다.
- 같은 카탈로그 조회의 동시 miss는 프로세스 내부 잠금으로 합친다. GPU 추론은 gate 획득 후 캐시를 다시 확인한다. 여러 AI 서버 사이의 분산 single-flight는 구현하지 않았다.
- AI gate가 가득 차거나 대기 시간이 지나면 HTTP 503, `GPU_BUSY`, `Retry-After: 2`를 반환한다. 백엔드 워커는 해당 작업을 실패로 종료하지 않고 대기열로 돌린다. 실제 추론 실패/OOM은 무한 재시도로 바꾸지 않는다.

## 실제 검증

| 시험 | 관측 결과 | 해석 범위 |
|---|---|---|
| 현재 6개 데이터셋 목록 | 원본 조회 중앙값 134.2ms → Redis 적중 9.8ms | 원본 5회, 캐시 20회 교차 측정. Windows localhost/RDS/Redis 경로의 소량 측정 |
| 캐시가 빈 목록에 10개 동시 요청 | 원본 로더 1회, 10개 응답 내용 일치 | 로더 한 번에 여러 SQL이 포함됨. SQL 한 개 실행이라는 뜻은 아님 |
| 실제 GPU CLIP 최초 요청 + 동일 입력 10회 | 실제 추론 1회, 11개 응답 완전 일치. L1 중앙값 2.37ms | 첫 요청 1.370초는 첫 forward 초기화 비용 포함. 일반 추론 평균으로 사용하지 않음 |
| AI 서버만 재시작한 후 동일 입력 | Redis 적중 1회, GPU 추론 0회, 이전 응답과 일치 | 첫 Redis 경로 응답 131.4ms, 단 1회. steady-state Redis 평균과 다름 |
| 서로 다른 문장 10개 동시 요청 | 실제 GPU 추론 10회, 모두 완료, 종료 시 실행·대기 0 | 이 표본에서 OOM/대기 거부 없음. 전체 VESPA 씬 10개 동시 처리 시험이 아님 |
| Redis 실제 중단 | 카탈로그 RDS fallback 응답 293ms·내용 동일, 새 CLIP 추론 정상 | 캐시 재시작 후 조회 복구 확인 |
| 기존 업로드 nuScenes 준비 상태 | CLIP·VESPA·recording 모두 READY | 읽기 전용 capability 확인. 새 VESPA 전체 씬 추론은 실행하지 않음 |
| 회귀 테스트 | Linux Python 37개, 임시 PostgreSQL의 Java 13개, 업로드 Python 17개 통과 | Java 시험에 GPU_BUSY → PENDING → 정상 완료 포함. 합계 67개 |

Windows에서 기존 VESPA 경로 테스트 하나는 역슬래시 fixture 때문에 실패했다. 실제 배포 환경인 Linux에서 해당 테스트를 포함한 관련 37개가 통과했다. 경로 검증을 느슨하게 바꾸지 않았다.

증거: [목록 측정](evidence/redis-serving-2026-11-30/catalog-benchmark.json), [최초 CLIP](evidence/redis-serving-2026-11-30/ai-cold.json), [재시작·동시 CLIP](evidence/redis-serving-2026-11-30/ai-warm.json), [장애 시험](evidence/redis-serving-2026-11-30/outage.json), [Java 테스트](evidence/redis-serving-2026-11-30/java-summary.json).

## 남은 운영 조건

**2026-12-01 갱신:** 아래 디스크 부족은 pip 다운로드 캐시 정리로 여유를 약 11.6GiB로 확보해 해소했다. 실제 신규 업로드·중복 매칭·Redis 무효화·HTTP 파일 검증을 완료했다. [후속 검증 기록](upload-cache-validation-2026-12-01.md)을 참고한다. 아래는 11월 30일 당시의 상태다.

검증 종료 시 **호스트 디스크 여유가 약 7.0GiB**였다. 기존 업로드는 `2 × 압축 파일 크기 + 9GiB`의 여유를 요구하므로 작은 CamVid 재업로드도 접수 단계에서 거부됐다. 따라서 이번 실행에서 업로드 완료 후 Redis generation 변경의 실파일 통합 시험은 끝내지 못했다. 업로드 코드의 회귀 테스트와 generation 경쟁 조건 테스트는 통과했다. 기존 데이터·다른 프로젝트의 이미지·Docker 볼륨은 삭제하지 않았다.

대용량 파일의 디스크 캐시 보존 정책, 전체 VESPA 씬의 최대 VRAM 측정, 사용자별 할당량/취소·대기열 길이 제한은 별도 과제다. 실행 수 1은 동시 실행에 의한 OOM 위험을 줄이지만, 한 작업이 VRAM을 초과하거나 다른 앱이 GPU를 차지하는 경우까지 막지는 못한다. GPU 사용률만으로 실행 수를 늘리지 않는다.

현재 Redis·AI·백엔드가 실행 중이며 앱 maintenance는 false로 재개했다. 서비스 실행 수나 계정 권한을 확장하지 않았다. 새로운 데이터 종류의 라벨링 모델을 추가한 작업은 아니다.

## 실행과 점검

```powershell
# 기존 보호된 설정 파일을 사용한다. 자격증명 내용을 출력하지 않는다.
docker compose --env-file "$env:LOCALAPPDATA/DriveScene2Label/hybrid/compose.env" -f compose.hybrid.yml -f compose.gpu.yml up -d redis-cache ai-server backend

# 로컬 카탈로그 API. 진행 중 업로드가 있으면 재시작을 거부한다.
# 최초 1회: python -m venv --system-site-packages .local/venvs/redis-serving
# .local/venvs/redis-serving/Scripts/python.exe -m pip install -r ai-server/requirements-cache.txt
./scripts/data_catalog/start.ps1 -Restart

Invoke-RestMethod http://127.0.0.1:8088/api/data-catalog/cache-status
docker exec drivescene-hybrid-ai-server-1 python -c "import urllib.request,json; print(json.load(urllib.request.urlopen('http://localhost:8000/runtime/cache')))"
```

`benchmark_cache.py`는 카탈로그 generation만 교체해 실제 조회를 측정한다. `verify_cache_outage.py`는 **실제 캐시를 잠깐 중지**하므로 점검 시간에만 실행한다. AI `tools/verify_cache_serving.py`는 컨테이너 안에서 `cold` 실행 → 해당 AI 컨테이너 재시작 → `warm` 순서로 실행한다. 수행 전 실행 중인 GPU 작업과 DB 대기열을 확인한다.

Redis는 여러 서비스의 작은 결과 공유에 쓰고, 기존 RDS 대기열은 그대로 사용한다. 이벤트를 여러 독립 서비스가 소비하고 과거 이벤트를 재처리해야 할 때 Kafka/Streams 전환을 다시 검토한다.

공식 근거: [Redis cache-aside](https://redis.io/docs/latest/develop/use-cases/cache-aside/), [메모리·LRU](https://redis.io/docs/latest/develop/reference/eviction/), [PostgreSQL 16 SKIP LOCKED](https://www.postgresql.org/docs/16/sql-select.html), [NVIDIA 추론 캐시의 적용 조건](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/response_cache.html).
