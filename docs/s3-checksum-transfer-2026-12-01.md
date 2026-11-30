# S3 체크섬 검증과 대용량 전송 실측 — 2026-12-01 KST

현재 로컬 카탈로그 업로드(A2D2·CamVid·KITTI)의 신규 원본 저장은 **S3 서버가 계산한 SHA-256 체크섬을 조회해 검증**한다. 파일 전체를 다시 다운로드하던 검증을 대체했다. 원본 파일별 SHA-256·RDS 트랜잭션·중복 매칭은 유지했다. nuScenes의 기존 Java 업로드 경로, S3 직접 브라우저 업로드, 클라우드 작업 서버는 이번 변경에 포함하지 않았다.

## 검증 방식과 호환성

- 작은 객체: `IfNoneMatch=*`, `ChecksumAlgorithm=SHA256`, 로컬 manifest의 SHA-256을 Base64로 전달한다. S3가 업로드 바이트의 체크섬을 확인하며 `HeadObject(ChecksumMode=ENABLED)` 결과의 크기·체크섬을 다시 비교한다.
- 64MiB 이상 객체: classic boto3 managed multipart를 사용한다. 로컬 전체 SHA-256이 manifest와 일치하는지 검사하면서 파트별 SHA-256의 composite 값을 계산한다. S3의 `COMPOSITE` 체크섬과 파트 수까지 비교한다. 전체 SHA-256이나 ETag와 혼동하지 않는다.
- 신규 객체에서 체크섬이 없거나 다르면 실패한다. 오류를 성공으로 간주하지 않는다.
- 조건부 PUT의 412로 기존 객체를 재사용하고 SHA-256 체크섬이 없을 때만 기존의 전체 GET·SHA-256 검증을 실행한다. `IfMatch`로 조회한 객체의 변경도 감지한다.
- 작은 객체 병렬 전송과 큰 객체 multipart를 별도 단계로 실행해 바깥 작업 수 × multipart 동시성이 중첩되지 않게 했다. 작업당 기본 최대 4개 전송, 기존 업로드 작업자 최대 2개다.
- 기존 S3 권한을 사용하며 새 인프라·권한·의존성을 추가하지 않았다. 검증용 GET 트래픽은 줄지만 SHA-256 계산과 HEAD 요청 비용은 남는다. 비용 항목은 [S3 요금](https://aws.amazon.com/s3/pricing/)을 따른다.

근거: [S3 업로드 체크섬](https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity-upload.html), [multipart SHA-256 확인](https://docs.aws.amazon.com/AmazonS3/latest/userguide/tutorial-s3-mpu-additional-checksums.html), [HeadObject](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadObject.html).

## 이 PC → 서울 S3 실측

구성별 2회, 순서를 교차해 측정했다. 256MiB 난수 파일 1개와 그중 128MiB를 16MiB × 8개로 나눈 객체를 사용했다. 매번 새 시험 키를 사용했고 모두 정리했다. DB에는 이 합성 시험 데이터를 넣지 않았다. 시험 전송량은 총 업로드 2.5GiB, 독립 전체 재조회 감사 0.5GiB다.

| 대상 | 동시 전송 | 파트 크기 | 업로드 중앙값 | 체크섬 확인 중앙값 |
|---|---:|---:|---:|---:|
| 256MiB multipart | 4 | 16MiB | 6.192초 | 0.021초 |
| 256MiB multipart | 4 | 32MiB | 5.927초 | 0.025초 |
| 256MiB multipart | 8 | 16MiB | 7.004초 | 0.030초 |
| 256MiB multipart | 8 | 32MiB | 7.153초 | 0.036초 |
| 16MiB 객체 8개 | 4 | 해당 없음 | 3.274초 | 0.053초 |
| 16MiB 객체 8개 | 8 | 해당 없음 | 4.460초 | 0.031초 |

256MiB 파일의 별도 전체 재다운로드·SHA-256 검증은 9.045초·8.485초, 중앙값 **8.765초**였다. 같은 파일의 S3 체크섬 확인은 중앙값 **0.021초**, 다운로드 본문 **0바이트**였다. 이는 검증 단계의 개선이며 업로드 회선 자체가 수백 배 빨라졌다는 의미가 아니다. 독립 재조회에서 원본 SHA-256 일치도 확인했다.

**적용값은 동시 4개·multipart 파트 16MiB 유지.** 8개는 두 유형 모두 느렸다. 32MiB는 소량 표본에서 약 4% 빨랐으나 실행 편차도 있어 안정적인 개선으로 판단하지 않았다. 새 병목 완화는 전체 검증 다운로드 제거와 중첩 동시성 제한이다. 멀티파트 업로드에는 로컬 사전 체크섬 계산 시간이 포함된다. 이 숫자는 이 PC와 현재 회선의 소량 합성 시험이며 기존 34.9MB 데이터셋과 속도를 직접 비교하지 않는다.

## 실제 서비스 적용 확인

기존 CamVid 원본에서 3프레임·7파일·3마스크를 묶은 633,994바이트 ZIP을 업로드했다. `catalog-6`으로 등록했고 전체 목록은 8개 인스턴스다. S3 저장 0.360초, 체크섬 검증 0.028초, 검증 다운로드 0바이트, RDS 등록 0.278초였다. 전체 1.395초는 캐시 priming 검증 요청도 포함한 단일 표본이다. Redis 갱신과 다음 조회의 캐시 적중, 임시 파일 정리를 확인했다.

카탈로그 6개 인스턴스의 172파일·57프레임·183라벨 원본/DB 일치 및 기존 nuScenes·KITTI 행 수 보존을 확인했다. 업로드 회귀 테스트 20개가 통과했다. 손상 체크섬·누락 체크섬·크기 불일치·multipart 전체값 혼동·원본 변경·구버전 GET 스트림 종료를 검사한다.

실제 검증 도중 카탈로그 재시작 직후 502가 한 번 발생해 작업 생성 없이 실패했다. 재시작 스크립트가 HTTP 준비 상태를 기다리도록 보완했다.

재현:

```powershell
.local/venvs/redis-serving/Scripts/python.exe scripts/data_catalog/benchmark_transfer.py --output .local/redis-serving/transfer-benchmark.json
.local/venvs/redis-serving/Scripts/python.exe -m pytest scripts/data_catalog/test_uploads.py -q
./scripts/data_catalog/start.ps1 -Restart
```

증거: [전체 전송 실측](evidence/s3-transfer-2026-12-01/transfer-benchmark.json), [실제 신규 업로드](evidence/s3-transfer-2026-12-01/upload-checksum-new.json), [원본·DB 검증](evidence/s3-transfer-2026-12-01/verification.json).
