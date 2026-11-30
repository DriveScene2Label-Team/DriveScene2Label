# 혼합 데이터셋·DB·전송 구성 기록

기준: 2026-11-30 KST. 사용자 요청: LiDAR 유무가 다른 3~4종을 1GB 이내로 시작하고, 데이터셋 단위 목록과 확장 가능한 DB 구조, 병렬 전송을 적용한다.

## 데이터 목록과 원본 링크

| 데이터 | 현재 적재 범위 | 적재 센서·라벨 | 원본 |
|---|---|---|---|
| nuScenes | 기존 v1.0-mini, 10씬·404프레임 | 기존 다중 센서·3D GT | [공식 홈페이지](https://www.nuscenes.org/) · [다운로드 안내](https://www.nuscenes.org/download) |
| KITTI Object | 기존 training 첫 50장 | 왼쪽 컬러 카메라·보정값·3D GT 204개·DontCare 145개. 현재 적재본에는 LiDAR 파일 없음 | [공식 3D Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d) |
| A2D2 | 20180807_145028 시퀀스의 주석 있는 앞쪽 중앙 카메라 첫 16장 | 대응 LiDAR NPZ·3D GT 88개·카메라 메타데이터·보정값, 총 67파일 | [공식 설명](https://a2d2-dataset.github.io/) · [AWS Open Data](https://registry.opendata.aws/aev-a2d2/) |
| CamVid | SegNet 튜토리얼 train 첫 24장 | 카메라·픽셀 분할 마스크 24개, 총 49파일. LiDAR·3D GT·보정값 없음 | [CamVid 원본 프로젝트](http://mi.eng.cam.ac.uk/research/projects/VideoRec/CamVid/) · [연구팀 SegNet 배포](https://github.com/alexgkendall/SegNet-Tutorial) |

신규 A2D2+CamVid 원본 파일 합계 **74,816,702바이트**, 저장 ZIP 6개 합계 **74,843,774바이트**. 기존 nuScenes·KITTI는 재다운로드하거나 중복 저장하지 않았다. 선택한 일부 파일의 적재 시험이며 학습·평가용 대표 표본이라고 주장하지 않는다.

CamVid는 원본 고해상도 전체 배포가 아니라 연구팀의 SegNet 튜토리얼 변형이다. 소스 커밋은 `bb68b64e72cb004b3ed927fee0f5624dd8097498`로 고정하고 Git blob SHA-1을 확인했다. A2D2 원본 파일과 이용 조건은 변경하지 않고 보존했다. A2D2는 [CC BY-ND 4.0](https://creativecommons.org/licenses/by-nd/4.0/); 다른 데이터의 재배포·상업적 이용 조건은 각 원본 사이트를 따른다.

BDD100K도 검토했으나 공식 다운로드 서버가 조회 시 연결되지 않아 이번 적재에 포함하지 않았다. [BDD100K 공식 다운로드 문서](https://github.com/bdd100k/bdd100k/blob/master/doc/source/download.rst).

## 현재 네트워크: 실제 AWS 조회 결과

- 서울 리전 `ap-northeast-2`, VPC `vpc-0ea8c7626ddfc1cde`.
- RDS `ds2l-hybrid-database`: PostgreSQL 16.15, `db.t4g.small`, gp3 20GiB, 저장 암호화 활성.
- RDS `PubliclyAccessible=true`. 두 DB 서브넷이 연결된 라우팅 테이블 `rtb-0ca09477e29ad051b`의 기본 경로는 `0.0.0.0/0 → igw-006c72a6b886a738d`.
- DB 보안 그룹은 TCP 5432를 현재 로컬 PC 공인 IPv4의 `/32` 한 개에만 허용한다. 클라이언트는 `sslmode=verify-full`로 서버 인증서·호스트를 확인한다.
- 이 VPC에 VPC Endpoint는 0개였다. 현재 로컬→RDS 경로에 NAT나 VPN을 사용하지 않는다.
- S3는 VPC 내부에 놓인 서버가 아니라 지역 서비스다. 현재 로컬 프로세스가 HTTPS 서명 URL로 접근한다. 버킷은 SSE-S3(AES256), Block Public Access 네 항목 모두 활성.

```mermaid
flowchart LR
  PC[로컬 적재 프로세스] -->|HTTPS · 서명 URL| S3[(서울 S3)]
  PC -->|TLS · 허용된 공인 IP| IGW[Internet Gateway]
  IGW --> RDS[(서울 RDS)]
```

## 속도·보안 비교와 권장 방향

| 구성 | 속도 관점 | 보안과 비용 |
|---|---|---|
| 현재 로컬→공개 S3·RDS | 로컬 업로드 회선과 인터넷 지연의 영향을 받음 | IP 제한·TLS. 추가 작업 서버 비용 없음 |
| 같은 VPC의 작업 서버→S3 Gateway Endpoint·비공개 RDS | DB 왕복 지연과 로컬 재전송을 줄일 수 있어 대량 적재에 적합 | DB 외부 접속 차단 가능. 작업 서버 비용 발생 |
| 로컬→VPN→비공개 RDS | 로컬 회선 한계는 남음. VPN 자체가 전송 속도를 보장하지 않음 | DB 노출 감소, VPN 비용·설정 추가 |
| NAT Gateway 경유 | 업로드 가속 수단이 아님 | NAT 이용 요금 추가 |

**대량 확장 시 권장**: 같은 리전·VPC 안에서 적재하고 RDS는 사설 주소로 접근, S3는 Gateway Endpoint를 사용한다. 가능하면 작업 서버와 DB의 AZ 배치도 고려한다. 실측 전 절대적인 최고 속도나 개선 배수를 보장하지 않는다.

[S3 Gateway Endpoint 공식 문서](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html): 엔드포인트 자체 추가 요금은 없으며 IGW/NAT 없이 VPC에서 S3에 접근할 수 있다. 로컬 PC에서 이 엔드포인트를 직접 사용해 인터넷을 가속하는 구조는 아니다. [S3 비용 항목](https://aws.amazon.com/s3/pricing/) · [VPC/NAT 비용](https://aws.amazon.com/vpc/pricing/) · [EC2 비용](https://aws.amazon.com/ec2/pricing/).

이번에는 승인된 작은 표본을 기존 연결로 적재했다. 신규 EC2·NAT·VPN·Endpoint 생성이나 RDS 공개 여부 변경은 수행하지 않았다.

## 스키마와 UI

새 `data_catalog_*` 테이블은 데이터셋·보관 ZIP·시퀀스·프레임·파일·라벨·적재 이력을 구분한다. 파일은 SHA-256, 바이트 수, 원본 경로, 센서, ZIP 내부 경로와 S3 키를 연결한다. 라벨은 종류·출처·좌표계·원본 JSON을 보존한다. 존재하지 않는 LiDAR·3D 정답·시간·추적 관계는 만들지 않는다.

기존 nuScenes와 KITTI 테이블은 유지하고 공통 읽기 API에서 함께 보여준다. 기존 nuScenes 업로드가 DB에 완료되면 목록에도 조회된다. 새 데이터 종류는 원본 어댑터와 manifest로 추가할 수 있다. 후속 요청에 따라 업로드 화면을 **데이터 업로드**로 바꾸고 nuScenes·KITTI Object·A2D2·CamVid(SegNet) 파일 구조 판별과 자동 DB 매칭을 연결했다. [업로드·캐시·Redis 검토와 실측](cache-redis-upload-review-2026-11-30.md).

nuScenes의 파일 수 31,206개는 DB에 등록된 센서 파일 수이며 원본 archive의 모든 항목 수를 뜻하지 않는다. 누락된 크기·해시를 임의로 채우지 않는다.

- [데이터셋 목록](http://127.0.0.1:5173/datasets): 종류·센서·파일 수·용량·상태, 검색과 LiDAR 필터.
- 상세: 프레임·씬 진입, 파일 목록 페이지, 저장 묶음·원본·이용 조건 링크.
- KITTI는 기존 작업 화면으로, nuScenes는 기존 씬 목록으로 연결된다.
- A2D2·CamVid는 원본 프레임과 원본 라벨 정보를 확인한다. 새 데이터의 3D 투영·자동 라벨링 모델 연결은 미구현.

## 전송과 DB 적재

- 원본 다운로드 최대 6개 동시 처리, 미리 크기를 확인해 신규 데이터 1GB 한도 적용.
- 약 16MiB 단위의 ZIP 묶음을 만들어 S3에 **최대 4개 파일 동시 업로드**. 단일 객체의 S3 multipart와는 별도 방식이다.
- `If-None-Match: *`로 기존 키 덮어쓰기 방지. 시간 제한·재시도·서명 URL 자동 삭제. S3에서 전체를 다시 받아 모든 ZIP과 멤버 SHA-256 검증.
- RDS는 `COPY FROM STDIN`, 데이터셋별 원자적 트랜잭션, 최대 2개 데이터셋 병렬 적재. advisory lock과 불변 manifest로 중복·충돌을 검증한다.
- 기존 Java 대형 파일 multipart 구현은 별도로 유지한다. 현재 컨테이너에서 활성화된 설정은 1GiB 초과·16MiB 파트·최대 4파트다. 이전 실험에서 모든 파일이 반드시 빨라진 것은 아니었다. [기존 실험 기록](s3-java-optimization-2026-11-18.md).

## 실측·검증

- 최초 신규 6개 ZIP 74,843,774바이트의 업로드+전체 재다운로드+파일 검증은 5.863초였다. 이 값을 순수 업로드 속도로 표기하지 않는다. 116개 원본 파일의 SHA-256을 확인했다.
- 동일 6개 ZIP의 **GET 비교** 중앙값: 순차 4.225초 → 4동시 3.069초(각 2회, 약 27.3% 단축). 다운로드 측정이며 PUT 성능이 아니다.
- RDS 동일 TLS 연결에서 원본 라벨 JSON 512행을 임시 테이블에 적재: executemany 0.0570초 → COPY 0.0331초(각 2회). 연결·외래키·커밋을 제외한 마이크로벤치마크이며 모두 롤백했다.
- 원본 필드·파일 해시·라벨 payload와 RDS 왕복 일치, 재실행 시 중복 없음, 기존 nuScenes·KITTI 행 수 보존을 확인했다. TLS 1.3.
- 후속 브라우저 업로드 시험으로 A2D2 8프레임과 CamVid 4프레임을 별도 등록했다. 실제 PUT/전체 업로드 시간 및 Redis 장단점은 [후속 검토](cache-redis-upload-review-2026-11-30.md)에 구분했다.

실행·재현 절차는 [적재 도구 README](../scripts/data_catalog/README.md)를 참고한다.
