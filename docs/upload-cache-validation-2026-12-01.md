# 업로드 디스크 여유 확보와 Redis 갱신 검증 — 2026-12-01 KST

11월 30일 [Redis 설정 기록](redis-gpu-serving-2026-11-30.md)의 디스크 부족으로 남아 있던 실제 업로드 검증을 완료했다.

## 공간 확보

C: 여유 공간을 약 **7.0GiB → 11.6GiB**로 늘렸다. 물리 디스크나 파티션을 확장한 것이 아니라, 확인한 `%LOCALAPPDATA%/pip/cache/http-v2`, `http`의 다운로드 캐시 **4.594GiB**를 정리했다. 설치된 패키지, 직접 빌드한 wheel, 데이터셋, 모델, Docker 이미지·볼륨은 보존했다. 추후 같은 패키지를 설치하면 다운로드가 다시 필요하다.

업로드의 기존 조건 `2 × 압축 파일 크기 + 9GiB`는 유지했다. 공간 부족 오류에는 현재 여유와 필요한 GiB를 표시한다. 실제 HTTP 검사에서 5GB 파일의 접수 요청은 `현재 11.57GiB, 필요 18.31GiB`로 거부됐으며 파일 본문이나 새 작업은 생성하지 않았다. 현재 공간은 계획했던 작은 표본 적재에 사용할 수 있지만, 5GB 최대 크기 업로드나 여러 대형 작업의 동시 실행을 보장하지 않는다.

## 실제 업로드와 조회

기존 로컬 원본의 CamVid 4프레임 중 2프레임과 대응 마스크, README를 원본 바이트 그대로 새 ZIP으로 묶었다. 새 데이터셋은 `catalog-5`로 보존했고 전체 목록은 6개에서 **7개 인스턴스**가 됐다. 데이터 종류는 기존 4종 그대로다.

| 검증 | 결과 |
|---|---|
| CamVid 422,594바이트 신규 업로드 | COMPLETED, S3 PUT·전체 재조회 SHA-256·RDS 등록 성공. 2프레임·5파일·2마스크 |
| 신규 업로드 단계별 시간 | HTTP 조각 전송 0.048초, S3 저장 0.399초, S3 재조회 검증 0.094초, RDS 등록 0.265초 |
| 동일 CamVid 재업로드 | `catalog-5`, created=false. 추가 데이터셋 없이 기존 원본에 매칭 |
| A2D2 34,910,584바이트 재업로드 | 4개 조각 병렬 전송 0.302초. `catalog-3`, created=false. 8프레임·35파일·62라벨 유지 |
| Redis 목록 갱신 | 세 업로드 모두 완료 직전 priming한 generation이 변경됨. 완료 후 원본 로더 1회, 다음 조회는 캐시 적중 |
| 완료 후 업로드 임시 파일 | 세 작업 모두 source.archive·expanded 정리 확인 |
| 새 파일 HTTP 조회 | 이미지 2개·마스크 2개·README의 5개 파일 바이트 수와 SHA-256 일치 |
| RDS와 로컬 원본 검증 | 카탈로그 5개 인스턴스, 165파일·54프레임·180라벨의 필드와 해시 일치. 기존 nuScenes·KITTI 행 수 유지 |
| 회귀 테스트 | 업로드 테스트 18개 통과. 공간 부족 시 필요한 용량을 알리고 작업을 만들지 않는 검사 포함 |

전체 검증 소요는 신규 CamVid 1.870초, 같은 CamVid 0.485초, A2D2 재업로드 1.274초였다. **각각 한 번의 로컬 HTTP 표본이며, 완료 요청 전 캐시 priming·조회도 포함한다.** 순수 업로드 성능 평균으로 사용하지 않는다. 재업로드는 실제 S3 PUT·DB INSERT를 생략하므로 신규 전송 속도와 직접 비교하지 않는다.

이번 작업에서는 GPU 추론을 추가 실행하지 않았다. [앞선 CLIP·GPU 제한 검증](redis-gpu-serving-2026-11-30.md)의 결과를 유지한다. 새 데이터 종류에 대한 라벨링 모델 연결과 전체 VESPA 씬의 최대 VRAM 측정은 별도다.

## 재현

아래 명령은 기존 로컬 Redis·카탈로그·Vite와 S3/RDS 설정을 사용하고, 이미 등록된 파일의 재업로드를 검사한다. 데이터는 삭제하지 않는다. 캐시 카운터를 비교하므로 다른 조회·업로드가 없는 점검 시 실행한다.

```powershell
.local/venvs/redis-serving/Scripts/python.exe scripts/data_catalog/verify_upload_cache.py .local/data-catalog/upload-check-camvid-2-redis.zip --expect-created no --output .local/redis-serving/upload-camvid-repeat.json
.local/venvs/redis-serving/Scripts/python.exe scripts/data_catalog/verify_upload_cache.py .local/data-catalog/upload-check-a2d2-8.zip --expect-created no --output .local/redis-serving/upload-a2d2-repeat.json
.local/venvs/redis-serving/Scripts/python.exe scripts/data_catalog/verify.py
.local/venvs/redis-serving/Scripts/python.exe -m pytest scripts/data_catalog/test_uploads.py -q
```

증거: [공간 검사](evidence/upload-cache-2026-12-01/storage-check.json), [신규 CamVid](evidence/upload-cache-2026-12-01/upload-camvid-new.json), [CamVid 중복 매칭](evidence/upload-cache-2026-12-01/upload-camvid-repeat.json), [A2D2 중복 매칭](evidence/upload-cache-2026-12-01/upload-a2d2-repeat.json), [HTTP 파일 검증](evidence/upload-cache-2026-12-01/upload-file-http-check.json), [RDS·해시 검증](evidence/upload-cache-2026-12-01/verification.json).
