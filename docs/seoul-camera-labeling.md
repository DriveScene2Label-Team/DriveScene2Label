# 서울에서 LiDAR 없이 주행 장면 라벨링하기

카메라 영상으로부터 깊이와 차량의 이동을 추정해 VESPA가 읽을 수 있는 nuScenes 장면을 만든다. 결과는 프레임별 3D 박스와 추적 ID다. 이 프로젝트는 학업용으로 UniDepth V2 가중치(CC BY-NC 4.0)를 사용한다. [모델과 설치 버전](../ai-server/ingest/gpu/README.md)

## 팀원이 사용하는 방법

1. 한 장면의 연속 프레임을 ZIP으로 묶는다. ZIP 최상위에 카메라 보정 파일 `rig.json`과 `images/`가 있어야 한다. 예를 들어 `images/CAM_FRONT/1000000.jpg`의 파일명은 마이크로초 단위 촬영 시각이다. `rig.json`의 채널명과 이미지 폴더명을 맞추고 해상도, 내부 파라미터, 차량 기준 카메라 위치와 회전을 제공한다. [입력 형식](camera-ingest-worker.md)
2. GitHub Actions의 `AWS environment`에서 `release-version` → `status`를 실행한다. `recovery.public_url`을 열어 팀 계정으로 로그인한 뒤 **업로드** 화면에서 ZIP을 선택한다. GPU가 기동된 상태에서 변환이 끝나면 서버가 데이터셋을 등록하고 VESPA 8class 작업을 예약한다. [서울 환경 상태 확인](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/aws-environment.yml)
3. 등록한 씬의 자동 라벨링 작업이 완료되면 작업대에서 프레임별 박스를 확인하고 JSON을 내려받는다. 카메라 전용 결과에는 `use_lidar=false`가 기록되며, 변환 ZIP의 `ingest.json`에는 깊이·자세 모델과 키프레임 수가 남는다. 실제 LiDAR가 있는 nuScenes 장면은 기존 센서 경로를 따른다.

## RabbitMQ와 GPU 한 대를 쓰는 이유

| 단계 | 처리 방식과 선택 이유 |
|---|---|
| 깊이 추정 | Spring이 업로드 ID를 내부 카메라 서비스에 전달한다. RabbitMQ의 `camera.depth`에서 작업을 받은 UniDepth V2가 픽셀별 깊이를 추정한다. 워커는 연이어 들어온 깊이 작업 묶음에서 모델을 재사용해 가중치 로딩을 줄인다. |
| 궤적·장면 변환 | `camera.convert`에서는 DROID-SLAM이 연속 영상과 깊이로 카메라 자세를 추정한다. 보정값으로 깊이 픽셀을 3차원에 투영해 가상 점군과 nuScenes ZIP을 만든다. 큐에는 작업 ID만 넣고 이미지·체크포인트·브로커 상태는 암호화 EBS에 보존한다. 다음 큐로 전달됐음을 확인한 뒤 이전 메시지를 처리 완료로 표시한다. |
| 자동 라벨링 | Fargate가 변환 결과를 등록한다. VESPA 8class는 기존 PostgreSQL 작업 큐에서 실행하며 카메라 전용 장면에는 `acc_M=2`를 적용한다. Fargate와 EKS가 같은 S3·DB를 사용하고 자동 라벨 작업은 Fargate에서 가져간다. |
| GPU 공유 | 서울 EC2 `g6.2xlarge`의 NVIDIA L4 한 장을 사용한다. 깊이 작업 묶음이 끝나면 UniDepth를 내리고, DROID-SLAM과 VESPA가 같은 GPU 잠금을 차례로 획득한다. RabbitMQ는 CPU에서 실행한다. 한 장면을 처리하는 데 필요한 GPU는 한 장이며, 동시 접수가 많아지면 추가 작업은 대기한다. |

## VPC와 실측

외부 진입점은 HTTPS 로드밸런서와 Cognito 로그인 프록시다. VPC 안에서 Spring은 사설 DNS로 카메라 서비스와 VESPA에 연결하고, RabbitMQ는 같은 GPU 호스트의 루프백에서 수신한다. S3 트래픽은 두 앱 서브넷의 S3 게이트웨이 엔드포인트를 지난다. 이 경로에는 NAT 게이트웨이와 엔드포인트 시간당 요금이 없다. [AWS S3 게이트웨이 설명](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)

12월 1일 서울에서 EKS 노드 → GPU 상태 확인은 첫 요청 제외 중앙값 2.30ms, EKS 노드 → 사설 PostgreSQL TCP 연결은 중앙값 2.47ms였다. GPU에서 동일 S3 객체의 4MiB를 5회씩 읽었을 때 게이트웨이 연결 전후의 반복 읽기 중앙값은 52.52ms와 49.64ms였다. 첫 요청은 각각 142.65ms와 156.06ms였다. 이는 AWS 내부 구간 측정이며, 사용자 PC의 업로드 속도는 인터넷 회선에도 좌우된다.

로컬 RTX 5060 Ti에서는 실제 nuScenes `scene-0061`의 카메라 6대·이미지 1,318장으로 UniDepth, DROID-SLAM, VESPA를 거쳐 38개 키프레임과 박스 1,477개를 얻었다. 대상에 따라 검출 품질이 달라진다. 이 장면에서 공통 키프레임 22쌍의 예측과 정답을 같은 클래스·중심 거리 2m로 비교한 정밀도/재현율은 카메라 전용 53.7%/26.4%, 원본 LiDAR 포함 71.5%/30.9%였다.

12월 2일 서울 L4에서 전방 RGB 40장(320×192, 10 Hz, 4초)과 보정값만 담은 합성 ZIP을 Fargate에 올렸다. 데이터셋 5의 작업 **#3**에서 UniDepth V2 깊이 40장, DROID-SLAM 자세 40개, 가상 LiDAR 8개를 확인했다. VESPA 8class 추론은 51.75초였고, 입력 생성부터 저장 결과 확인까지 95.22초가 걸렸다. 8개 키프레임에 박스 17개(방호벽 16, 트럭 1)가 저장됐다. 결과의 `use_camera=true`, `use_lidar=false`와 Fargate·EKS 양쪽 조회의 전체 좌표 해시 일치를 확인했다. 합성 장면은 처리·저장 경로를 검증하는 데 사용했다.

## 운영과 중지

GitHub **Actions → AWS environment → Run workflow**에서 브랜치 `release-version`을 선택한다. 기동이 끝나면 `status`의 `recovery.public_url`로 접속한다. 웹을 다시 만들면 주소가 달라질 수 있다. [작업 실행](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/aws-environment.yml) · [운영·복구 절차](aws-ecs-cicd.md#켜기끄기)

| 원하는 상태 | 내리기 → 다시 켜기 | 보관·복구 범위 |
|---|---|---|
| 팀 전체가 잠시 쉴 때 | `park` → `start` (`gpu=true`) | GPU EC2와 RDS를 정지하고 같은 인스턴스와 디스크로 재가동한다. 웹·ALB·Fargate 앱·EKS 클러스터와 노드는 제거했다가 다시 만든다. |
| 웹 조회를 유지하고 GPU를 자주 쓸 때 | `gpu-pause` → `gpu-resume` | 작업을 마무리한 뒤 GPU EC2를 정지한다. 같은 호스트의 150 GiB 루트 디스크와 모델 캐시를 보관한다. 웹·EKS·DB는 계속 실행된다. |
| 웹은 유지하고 GPU를 오래 쉬게 할 때 | `gpu-stop` → `gpu-start` | GPU EC2와 루트 디스크를 삭제한다. 다음 기동 때 새 호스트에 이미지·가중치를 받아야 한다. 카메라 전용 32 GiB EBS는 보존한다. |
| 장기 종료할 때 | `stop` → `start` | 검증한 RDS 스냅샷과 복구 기록을 남기고 DB 및 GPU 포함 런타임을 삭제한다. 다음 기동 때 DB를 복원한다. S3·ECR·카메라 EBS는 보존한다. |

## 서울 리전 운영비 추정

2026-12-02 KST 서울(`ap-northeast-2`) 온디맨드 USD 요율 기준으로 전체 서비스를 730시간 유지하면 **$1,182.17/월**이다. 저장소 요금을 포함한 시간당 환산액은 **$1.6194**다. 아래 추정은 세금·환율·크레딧·약정 할인 및 추가 사용량을 제외한다. [AWS 공식 단가 파일 안내](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/using-the-aws-price-list-bulk-api.html)

| 항목 | 운영 수량 | 서울 단가 | 730시간 예상 |
|---|---|---|---:|
| GPU EC2 | g6.2xlarge 1대, NVIDIA L4 1장 | $1.20208/시간 | $877.52 |
| EKS 제어 영역 | 1개, Kubernetes 1.37 표준 지원 | $0.10/시간 | $73.00 |
| EKS CPU 노드 | t3.large Linux 온디맨드 1대 | $0.104/시간 | $75.92 |
| ECS Fargate 앱 | x86 Linux, 1 vCPU + 2 GB × 1 | $0.04656/vCPU·시간 + $0.00511/GB·시간 | $41.45 |
| Fargate 앱 임시 저장 | 40 GiB 할당 중 기본 포함 20 GiB를 넘는 20 GiB | $0.000127/GB·시간 | $1.85 |
| ECS Fargate 웹 | x86 Linux, 0.25 vCPU + 0.5 GB × 1 | 동일 Fargate 단가 | $10.36 |
| RDS PostgreSQL | db.t4g.small Single-AZ 1대 | $0.051/시간 | $37.23 |
| RDS gp3 | 20 GB | $0.131/GB·월 | $2.62 |
| EBS gp3 | GPU 루트 150 + EKS 루트 80 + 카메라 전용 32 = 262 GB | $0.0912/GB·월 | $23.89 |
| ALB | 인터넷용 Application Load Balancer 1대, 2개 AZ | $0.0225/시간 | $16.43 |
| 공인 IPv4 | GPU 1, EKS 노드 1, 앱 1, 웹 1, ALB 2 = 6개 | $0.005/개·시간 | $21.90 |
| **합계** | | | **$1,182.17** |

### 사용 시간별 차이

웹·EKS·RDS를 한 달 730시간 켜 둔 경우의 **환경 전체 월 비용**이다. 두 방식 모두 GPU 자동 할당 공인 IPv4는 가동 시간만 과금한다. `gpu-pause`는 150 GiB 루트를 한 달 내내 보관하고($13.68/월), `gpu-stop`은 GPU 가동 시간만큼만 루트를 보관한다고 가정했다. [EC2 정지 시 보존 항목](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/how-ec2-instance-stop-start-works.html) · [EC2 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/ap-northeast-2/index.json)

| GPU 가동 시간 | GPU 컴퓨팅만 | `gpu-pause`로 루트 보존 | `gpu-stop`으로 루트 삭제 |
|---|---:|---:|---:|
| 월 8시간 | $9.62 | $310.66 | $297.13 |
| 하루 8시간 × 30일 | $288.50 | $590.70 | $581.52 |
| 월 730시간 | $877.52 | $1,182.17 | $1,182.17 |

### 추가 사용량과 종료 후 잔여 비용

12월 2일 서울 프로젝트의 보존량으로 계산하면 **약 $24.04/월**이다(730시간 환산). EBS·RDS $19.22에 S3 Standard 27.929 GiB, 공유 레이어 중복을 제거한 ECR 15.194 GiB, 비밀 5개, 프라이빗 DNS 영역 1개와 AI Cloud Map 인스턴스 1개를 포함한다. 계정 전체 청구액은 별도이며 RDS 증분 백업·요청·세금·짧은 자동 재가동과 재정지 기능의 비용은 이 추정에서 제외했다.

- **전체 `park`의 저장비는 월 환산 $19.22**다. GPU 루트와 카메라 EBS는 (150 + 32) × $0.0912 = $16.60, 정지한 RDS의 20 GB는 20 × $0.131 = $2.62다. ECR·S3·백업·비밀 등의 비용은 추가된다. RDS는 연속 정지 7일 후 자동 기동한다. 재정지 기능을 설치하면 30분 주기로 보관 상태인 동일 DB를 찾아 다시 정지한다. 그 사이의 DB 실행 시간($0.051/시간), Lambda와 로그 요청 등은 사용량에 따른다. 재정지 기능 없이 730시간 중 첫 168시간만 정지하면, 남은 562시간의 DB 컴퓨팅 $28.66을 더해 **$47.88**이다. [재정지 설정·확인](aws-ecs-cicd.md#켜기끄기) · [RDS 정지 기간·요금](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html)
- ALB 용량은 $0.008/LCU·시간입니다. 평균 1 LCU를 730시간 사용하면 **$5.84**가 더 듭니다. 배포 중 구·신 웹 태스크가 겹칠 수 있으며, 표는 목표 수량 1개를 기준으로 합니다. NAT Gateway는 조회 시점 0개였습니다. [ALB 요금](https://aws.amazon.com/elasticloadbalancing/pricing/) · [VPC 공인 IPv4 요금](https://aws.amazon.com/vpc/pricing/)
- 전체 `stop`은 운영 RDS 스냅샷을 생성·검증하고 복구 기록을 남긴 뒤 DB 인스턴스를 삭제합니다. 이후 카메라 EBS 32 GiB는 **$2.92/월**, 보존한 RDS 스냅샷은 청구 대상 실제 저장량 기준 **$0.095/GB·월**입니다. 예를 들어 청구 대상 백업 용량이 20 GB이면 **$1.90/월**입니다. DB의 할당 용량만으로 스냅샷 청구 용량을 확정할 수 없습니다. [RDS 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonRDS/current/ap-northeast-2/index.json)
- 사설 ECR 표준 저장은 **$0.10/GB·월**이며 저장소에 실제로 보관된 공유 레이어를 기준으로 합니다. S3 센서 데이터·결과·요청, 인터넷 및 리전 내 유료 전송, CloudWatch 로그, 백업·스냅샷, Secrets Manager, DNS·서비스 검색, 사용자 인증, 버스터블 CPU 초과 크레딧, gp3 추가 IOPS·처리량은 실제 사용분이 더해집니다. [ECR 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonECR/current/ap-northeast-2/index.json)

표는 서울 리전의 ECS·EKS·EC2·EBS·RDS·ELB·네트워크 인터페이스를 조회해 계산했습니다. EKS 1.37은 표준 지원 종료일이 2027-12-01로 확인됐습니다. EKS와 ECS가 공유하는 데이터베이스는 1회만 계산했습니다. [EKS 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEKS/current/ap-northeast-2/index.json) · [Fargate 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonECS/current/ap-northeast-2/index.json) · [RDS 서울 단가](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonRDS/current/ap-northeast-2/index.json)

이번 카메라 이미지 빌드는 서울 CodeBuild에서 18분 8초가 걸렸다. 빌드 컴퓨트 19분 기준 예상 비용은 일회성 $0.38이다. 위 서비스 상시 운영비와 별도다. [AWS CodeBuild 요금](https://aws.amazon.com/codebuild/pricing/)
