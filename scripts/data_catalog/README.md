# 여러 데이터셋의 공통 목록과 병렬 적재

로컬 UI: http://127.0.0.1:5173/datasets

원본 링크, 실제 받은 범위, VPC 연결과 성능 기록은 [작업 기록](../../docs/multi-dataset-catalog-2026-11-30.md)에 정리했다.

현재 Redis 조회 캐시·CLIP 캐시와 단일 GPU 실행 제한은 [설정·검증 기록](../../docs/redis-gpu-serving-2026-11-30.md)을 따른다. 카탈로그를 Redis와 함께 실행할 때는 `scripts/data_catalog/start.ps1 -Restart`를 사용한다. [12월 1일 후속 검증](../../docs/upload-cache-validation-2026-12-01.md)에서 디스크 여유 확보와 실제 업로드 후 DB 매칭·캐시 갱신을 확인했다. 공간 부족 시 현재·필요 GiB를 업로드 오류에 표시한다.

현재 업로드 경로는 [S3 체크섬·대용량 측정](../../docs/s3-checksum-transfer-2026-12-01.md)에 따라 신규 S3 객체를 전체 재다운로드 없이 검증한다. A2D2 프레임 화면에는 [원본 GT 이미지 박스](../../docs/gt-a2d2-preview-2026-12-01.md)를 표시한다.

CamVid와 CamVid 업로드본은 [원본 GT 분할 마스크](../../docs/gt-camvid-preview-2026-12-01.md)를 이미지에 겹쳐 표시한다. 표시 토글·불투명도·클래스 범례를 제공하며 원본 클래스 ID와 파일은 변경하지 않는다.

## 구조

- `schema.sql`: `data_catalog_dataset`, `archive`, `sequence`, `frame`, `asset`, `annotation`, `ingestion`, `migration`. 기존 nuScenes/Flyway·KITTI 스키마와 별도이며 기존 데이터를 복사하지 않는다.
- `prepare.py`: 공식 A2D2·연구팀 CamVid 배포의 작은 표본을 다운로드·검증하고 약 16MiB ZIP으로 분할한다. 파일 원본 바이트를 유지한다.
- `transfer.py`: 최대 4개 ZIP 동시 업로드, 전체 S3 다운로드·SHA-256 검증. 외부에서 발급한 짧은 수명 PUT/GET URL을 사용한다.
- `ingest.py`: 검증된 원본만 COPY로 적재. 각 데이터셋은 하나의 트랜잭션이고 두 데이터셋을 병렬 처리한다. 같은 manifest 재실행은 중복 삽입하지 않는다.
- `catalog_api.py`: 기존 nuScenes·KITTI와 새 데이터셋을 같은 조회 API로 제공한다. 파일 목록은 50개씩 페이지를 나눈다.
- `upload_adapters.py`, `upload_jobs.py`: 브라우저 업로드 구조 판별, 4MB 조각 병렬 전송·SHA-256 재시도, 실제 파일 관계 검사, S3 검증 후 RDS 매칭. 로컬 작업 진행은 SQLite에 보존한다.
- `s3_checksums.py`: 신규 객체는 S3의 계산된 SHA-256과 로컬 기대값·크기를 비교한다. Single PUT과 multipart COMPOSITE를 구분하며, 체크섬이 없는 기존 객체를 재사용할 때만 전체 SHA-256 재다운로드 검증을 유지한다.
- `benchmark_transfer.py`: 256MiB multipart와 16MiB 객체 8개로 동시성 4/8·파트 16/32MiB를 실측한다. 실제 S3 트래픽이 발생하며 이번 실행의 고유 시험 키와 로컬 시험 파일만 삭제한다.
- `verify.py`: 파일별 해시와 모든 프레임·원본 라벨 필드의 DB 왕복 일치, 기존 데이터 수 보존을 검증한다.
- `benchmark.py`: S3 GET 동시성 1/4 비교와 RDS 임시 테이블의 executemany/COPY 비교. DB 벤치마크는 롤백하고 영구 레코드를 남기지 않는다.

## 실행

저장소 루트에서 다음 명령으로 카탈로그 서버를 시작한다. 기존 하이브리드 환경의 로컬 DB 인증 파일과 연결 가능한 RDS가 필요하다. PostgreSQL 연결은 TLS `verify-full`을 사용한다.

```powershell
python -m venv .local/venvs/redis-serving
& .local/venvs/redis-serving/Scripts/python.exe -m pip install -r scripts/data_catalog/requirements.txt
./scripts/data_catalog/start.ps1
```

표본을 새로 준비하고 S3와 RDS에 적재할 때는 위 가상 환경에서 아래 명령을 실행한다.

```powershell
python scripts/data_catalog/prepare.py --a2d2-count 16 --camvid-count 24 --workers 6
python scripts/data_catalog/transfer.py --plan .local/data-catalog/transfer-plan.json --workers 4
python scripts/data_catalog/ingest.py --workers 2
python scripts/data_catalog/verify.py
python scripts/kitti/preview.py --port 8088
```

전송 전 manifest의 각 `archives` 항목에 대해 기존 버킷 `ds2l-189750306426-ap-northeast-2-data`의 PUT/GET 서명 URL을 발급한다. PUT은 `ContentType=application/zip`, `IfNoneMatch=*`를 서명하고 같은 HTTP 헤더를 보낸다. 이 작업에서는 AWS 연결 도구의 `get_presigned_url`을 사용했다. URL은 소스·문서·로그에 저장하지 않는다. 임시 plan은 전송 완료/실패 후 자동 삭제된다.

```json
{
  "bucket": "ds2l-189750306426-ap-northeast-2-data",
  "objects": [{
    "dataset_key": "manifest의 dataset_key",
    "archive": "part-0000.zip",
    "key": "manifest의 s3_key",
    "put_url": "발급한 PUT URL",
    "get_url": "발급한 GET URL",
    "headers": {"Content-Type": "application/zip", "If-None-Match": "*"}
  }]
}
```

프론트는 `frontend`에서 `npm run dev -- --host 127.0.0.1 --port 5173 --strictPort`. Node 요구 버전은 `frontend/package.json` 참조. Vite가 `/api/data-catalog/*`와 `/api/camera-catalog/*`를 로컬 8088로 프록시한다. nuScenes 씬을 열 때는 기존 8080 백엔드도 필요하다.

## 확장과 제약

새 종류는 manifest의 `family`, `modalities`, `label_types`, 원본 출처·이용 조건, 시퀀스·프레임·파일·라벨을 생성하는 어댑터를 추가한다. `annotation.payload`는 원본 JSON이며 좌표계·라벨 출처는 별도 필드다. 기존 데이터 유형에 맞지 않는 필드를 임의로 생성하지 않는다. 브라우저의 [데이터 업로드](http://127.0.0.1:5173/uploads)는 nuScenes·KITTI Object·A2D2·CamVid(SegNet)를 자동 판별한다. 임의 JPG·영상 또는 임의 데이터 형식까지 지원하는 것은 아니다.

업로드 서버는 기존 `%LOCALAPPDATA%/DriveScene2Label/hybrid/aws/session.json`의 S3 전용 역할을 읽는다. 새 업로드는 해당 역할의 기존 권한 범위인 `uploads/catalog/` 아래에 저장하며 권한을 확대하지 않는다. 인증 갱신은 기존 `scripts/hybrid/refresh-s3-session.py`를 사용한다. 로그인 세션이 만료되면 공식 `aws login --profile ds2l-seoul --region ap-northeast-2`가 필요하다. 비밀 값을 명령 인자·로그·소스에 넣지 않는다.

nuScenes는 8080의 기존 importer/worker가 필요하다. 다른 형식은 8088의 카탈로그 업로드 처리기가 등록한다. 새 형식의 자동 라벨링 모델 연결은 별도다. 최신 테스트·업로드 시간·캐시 한계는 [실측 기록](../../docs/cache-redis-upload-review-2026-11-30.md)에 있다.

이미 적용한 SQL 파일은 수정하지 않는다. 확장 시 새 번호의 마이그레이션과 체크섬 검증을 추가한다. 미완료 데이터셋은 트랜잭션에서 롤백되며 검증한 S3 원본은 재시도에 사용할 수 있도록 유지한다. 서비스는 loopback 전용이고 공개 배포용 인증·네트워크 설정은 별도다.

로컬 캐시는 `.local/data-catalog/restored`에 있으며 API는 응답 전 해시를 검증한다. 캐시가 없으면 현재 API는 실패를 알린다. S3 복원은 새 GET URL로 `transfer.py`를 재실행한다. 자동 인증 갱신이나 무인 재시작 후 캐시 복원은 구현하지 않았다.
