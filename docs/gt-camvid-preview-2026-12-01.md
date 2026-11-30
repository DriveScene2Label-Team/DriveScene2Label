# CamVid GT 분할 마스크 표시 — 2026-12-01

CamVid와 CamVid 업로드본의 프레임 미리보기에서 원본 GT 분할 마스크를 카메라 이미지에 겹쳐 표시한다. 라벨 파일 하나는 이미지 전체 픽셀의 클래스 ID를 담는 마스크 한 장이므로, 목록과 상세에 `GT 마스크 1장`으로 표시한다.

- GT 표시 토글, 불투명도 0~100%, 프레임에 실제 존재하는 클래스 범례를 제공한다. 기본 불투명도는 50%다.
- 클래스 ID 0~11과 색상 순서는 적재본과 같은 버전의 [SegNet 원본 시각화 코드](https://github.com/alexgkendall/SegNet-Tutorial/blob/bb68b64e72cb004b3ed927fee0f5624dd8097498/Scripts/test_segmentation_camvid.py)를 따른다. 미분류 ID 11은 투명하게 표시한다.
- 서버는 원본 PNG의 크기·SHA-256을 검증한 뒤 화면용 RGBA PNG를 메모리에서 생성한다. L/P 모드의 픽셀 인덱스를 클래스 ID로 사용하며, P 모드의 내장 RGB 팔레트를 클래스 ID로 오인하지 않는다.
- 원본 이미지와 마스크를 동일한 SVG 좌표계로 렌더링한다. 마스크 확대 시 픽셀 경계를 유지한다.
- 해당 프레임의 `GROUND_TRUTH`·`SEMANTIC_MASK`·`IMAGE_PIXELS` 라벨이 가리키는 CamVid segmentation 파일만 연결한다. 예측 결과를 GT로 표시하지 않는다.
- 마스크 로딩 실패를 알리고 재시도를 제공한다. 새 API 응답 필드가 이전 브라우저 캐시 때문에 숨겨지지 않도록 프레임 query key에 응답 버전을 추가했다.
- 원본 파일, DB 라벨, 기존 A2D2 박스 표시와 모델 설정은 유지했다. 모델 추론 없이 GT만 시각화한다.

검증:

- 기존 24프레임과 업로드 표본 4+2+3프레임, **총 33프레임·5,702,400픽셀**의 색·알파·클래스 범례 일치 및 원본 해시 보존 확인.
- Python 마스크/업로드 테스트 24개, React GT 마스크/박스 테스트 4개 통과. TypeScript와 Vite 배포 빌드 통과.
- 실제 브라우저에서 이미지 정렬, 10개 클래스 범례, 불투명도 50→55→50%, GT 끄기·켜기 확인.

[픽셀 검증 결과](evidence/gt-camvid-2026-12-01/verification.json) · [CamVid 화면](http://127.0.0.1:5173/datasets/catalog-1)
