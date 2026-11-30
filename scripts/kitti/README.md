# KITTI 카메라 데이터 적재와 로컬 확인

기존 서울 S3/RDS를 사용하는 카메라 데이터 적재 도구다. 기존 nuScenes 서비스와 Flyway 이력을 수정하지 않는다. 현재 확인 데이터는 공식 KITTI Object training의 `000000`~`000049` 50장이다. **학습용 첫 50장의 적재 시험이며 모델 평가용 validation split이 아니다.**

## 저장 구조

- S3: `ds2l-189750306426-ap-northeast-2-data`의 `datasets/kitti/` 아래 SHA-256으로 구분한 원본 ZIP. 이미지 50개, 보정값 50개, 라벨 50개와 manifest를 포함한다.
- RDS: 기존 `ds2l-hybrid-database`, DB `drivescene`, `public.camera_dataset`, `camera_frame`, `camera_asset`, `camera_annotation_gt`, `camera_schema_migration`.
- 원래 애플리케이션 계정은 DB `CREATE` 권한이 없고 `public`의 테이블 생성 권한이 있다. 별도 권한 확대 없이 `camera_` 접두사로 분리했다.
- 기존 `public.dataset` 등의 nuScenes 테이블에는 KITTI를 억지로 변환해 넣지 않는다. **기존 React 앱에 KITTI 목록·작업 화면을 통합했다.** nuScenes 씬 목록의 `카메라 데이터` 버튼으로 이동한다. KITTI 업로드·의미 검색·카메라 전용 자동 라벨링은 아직 연결하지 않았다.
- `camera_asset.archive_member`는 S3 ZIP 내부 경로다. 개별 150개 S3 객체가 아니며, DB에는 바이트 대신 경로·크기·SHA-256을 보관한다.

## 좌표와 라벨 의미

카메라 기준 X 오른쪽 / Y 아래 / Z 전방, 미터 단위다. `dimensions_hwl`은 높이·너비·길이이며, `rotation_y`는 카메라 Y축 회전(rad)이다. 원본 위치는 물체 바닥 중심으로 보존하고, 표시용 기하학적 중심은 `[x, y - h/2, z]`로 별도 저장한다. 이미지 투영은 원본 `P2` 행렬을 사용한다.

204개 `BOX_3D`와 145개 `IGNORE_2D`가 있다. `DontCare`의 -1/-1000 같은 원본 sentinel을 3D 박스로 취급하지 않는다. 원본 라벨 행을 보존하고 해당 행의 3D 필드는 NULL로 둔다. 현재 데이터는 **정답(GT)** 이며 모델이 자동 생성한 라벨이 아니다. 시계열·추적 ID·차량 전역 위치는 생성하지 않는다.

## 실행

저장소 루트에서 실행한다. 비밀번호는 기존 `%LOCALAPPDATA%/DriveScene2Label/hybrid/compose.env`에서 프로세스 내부로만 읽으며 출력하지 않는다. DB 접속은 RDS 인증서와 호스트를 검증하는 `verify-full`을 강제한다. Windows의 한글 경로와 libpq 호환을 위해 인증서 경로는 작업 디렉터리 기준 상대 경로를 사용한다.

```powershell
python -m pip install --target .local/kitti-ingest/vendor "psycopg[binary]==3.2.13"
python scripts/kitti/prepare.py --count 50
```

`prepare.py`는 공개 KITTI ZIP의 HTTP Range로 선택 파일만 다운로드하고 원본 CRC를 검사한다. 12.6GB 이미지 아카이브 전체를 받지 않는다. 로컬 산출물은 Git 제외 폴더 `.local/kitti-ingest`에 둔다.

초기 S3 전송은 AWS 연결 도구의 짧은 수명 PUT/GET URL로 수행했다. 재전송할 때 `transfer-urls.json`에 `bucket`, `key`, `put_url`, `get_url`, `headers`를 준비한다. PUT은 `Content-Type: application/zip`, `If-None-Match: *`로 서명하고 같은 헤더를 전달한다. URL 파일을 Git이나 공유 문서에 넣지 않는다. `transfer`는 완료/실패 후 URL 파일을 삭제한다. 이미 존재하는 키는 덮어쓰지 않으며, 다시 읽은 바이트의 SHA-256이 일치해야 다음 단계로 진행한다.

```powershell
python scripts/kitti/catalog.py transfer --urls .local/kitti-ingest/transfer-urls.json
python scripts/kitti/catalog.py preflight
python scripts/kitti/catalog.py ingest
python scripts/kitti/catalog.py verify
python scripts/kitti/preview.py --port 8088
```

RDS가 중지되어 있으면 기존 인스턴스만 시작한다. 이번 작업에서는 AWS 연결 도구의 `StartDBInstance`로 시작했고 새 인스턴스를 만들지 않았다. S3에는 별도의 시작 작업이 없다.

스키마 생성과 전체 적재는 하나의 DB 트랜잭션이며, 동일 dataset key/checksum 재실행은 기존 데이터를 검증하고 건너뛴다. 다른 checksum으로 같은 key를 쓰면 실패한다. `schema.sql`은 적용된 체크섬과 대조하므로 **기배포 SQL을 수정하지 말고 후속 버전 마이그레이션을 추가**해야 한다.

## 로컬 확인

[기존 앱에서 KITTI 열기](http://127.0.0.1:5173/camera-datasets/kitti?frame=000049) · [프레임 목록](http://127.0.0.1:5173/camera-datasets/kitti/frames) · [통합 데이터 목록](http://127.0.0.1:5173/datasets)

위의 `preview.py`는 KITTI 조회와 통합 데이터 카탈로그·업로드 API를 제공한다. KITTI 조회 경로는 읽기 전용이다. 별도 HTML 뷰어는 제거했고 루트 주소 `8088/`는 기존 앱의 데이터 목록으로 이동한다. 통합 업로드는 [별도 안내](../data_catalog/README.md)를 참고한다. 다른 터미널에서 프론트도 실행한다.

```powershell
cd frontend
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Node 버전은 `frontend/package.json`의 engines를 따른다. 로컬 설치본을 쓰려면 `../.local/tools/node-v24.22.2-win-x64/node.exe node_modules/vite/bin/vite.js --host 127.0.0.1 --port 5173 --strictPort`로 실행할 수 있다.

Vite는 `/api/camera-catalog/*`를 `127.0.0.1:8088`로 전달한다(`CAMERA_API_PROXY_TARGET`으로 변경 가능). 기존 nuScenes API는 기존 `/api` 프록시와 `8080` 백엔드를 사용한다. KITTI 페이지 자체에는 nuScenes 백엔드가 필요하지 않다. nuScenes 목록까지 확인하려면 기존 `drivescene-hybrid-backend-1` 컨테이너도 실행한다. Vite preview에도 동일한 프록시를 적용했다. 이 연결은 로컬 개발용이며 배포 환경의 라우팅은 별도 설정이 필요하다.

API 요청마다 RDS를 읽기 전용 트랜잭션으로 조회한다. 프론트는 React Query로 조회 결과를 캐시한다. 이미지는 S3에서 재다운로드한 캐시를 사용하고, 응답 전에 RDS의 해시와 비교한다. 실시간으로 매 이미지마다 S3 GET을 수행하는 구조는 아니다. 기존 앱의 도구 모음·테마·객체 패널을 재사용하며, 2D/3D/제외 영역 표시, 객체 선택·숨기기, 프레임 이동, 위에서 본 위치(BEV)를 지원한다. 서버는 loopback에만 바인딩된다. Vercel·공개 터널·GPU 서비스는 이 도구에 필요하지 않다.

검증 명령:

```powershell
python -m unittest discover -s scripts/kitti -p test_catalog.py -v
python scripts/kitti/verify_local.py
```

산출물: `prepared.json`, `s3-roundtrip.json`, `db-preflight.json`, `ingest-created.json`, `ingest-repeated.json`, `verification.json`, `local-verification.json`. 로컬 서버 로그는 `preview.stdout.log`, `preview.stderr.log`, PID는 `preview.pid`다. 서버를 종료해도 RDS는 자동으로 중지되지 않는다. 사용을 마친 RDS는 별도 중지가 필요하며 S3와 DB 저장공간 비용은 계속 남는다.

공식 데이터 설명: https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d

원본 공개 배포 ZIP: https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_image_2.zip · https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_calib.zip · https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_label_2.zip
