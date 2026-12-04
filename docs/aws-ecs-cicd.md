# release-version: 서울 AWS 환경

대상 계정은 `189750306426`, 리전은 **서울 `ap-northeast-2`**다. 관리 계정에는 애플리케이션을 배포하지 않는다. GitHub 기본 브랜치, PR 검사 대상, push 배포 및 수동 실행 브랜치는 `release-version`이다.

카메라 원본 업로드 방법, RabbitMQ와 한 장의 GPU를 쓰는 이유, 서울 구성의 시간당·월간 예상 비용은 [카메라 전용 라벨링 운영 안내](seoul-camera-labeling.md)에 정리했다.

## 구성과 보관

`infra/aws/templates.py`가 CloudFormation 템플릿 7개를 생성한다. VESPA 라벨 작업 큐는 기존 PostgreSQL claim/locking을 사용한다.

| 스택 | 역할 | stop 이후 |
|---|---|---|
| ds2l-foundation | VPC, 비공개 S3, ECR, Secrets Manager, IAM/OIDC, 빈 ECS 클러스터, 내부 DNS | 유지 |
| ds2l-park-guard | EventBridge 30분 주기와 Lambda. 보관 중 자동 기동한 RDS만 다시 정지 | 유지 |
| ds2l-database | 사설 PostgreSQL 16 + pgvector, db.t4g.small | 검증한 수동 스냅샷·복구 기록 보존 후 인스턴스 삭제 |
| ds2l-eks | EKS 클러스터와 CPU EC2 t3.large 1대 | 노드·클러스터 삭제 |
| ds2l-app | 프런트엔드와 Spring API, ECS Fargate 1 vCPU / 2 GiB | 서비스·태스크 삭제 |
| ds2l-gpu | ECS용 EC2 g6.2xlarge 1대, VESPA + CLIP, 선택적 카메라 워커 | EC2·캐시 디스크·서비스 삭제, 별도의 카메라 EBS 보존 |
| ds2l-web | AWS 제공 HTTPS 주소, ALB, 0.25 vCPU / 512 MiB 로그인 프록시 | ALB·프록시 제거, Cognito 사용자와 세션 키는 foundation에 보존 |

EKS와 Fargate는 같은 앱 이미지 digest, RDS, S3, GPU를 사용한다. 자동 라벨 worker는 **ECS만** 실행한다. EKS는 업로드·수정·다운로드 API를 제공한다. GPU EC2는 EKS 노드가 아니다.

EKS 배포는 저장소의 `infra/aws/charts/`에 보관한 AWS Secrets Store CSI Provider Helm 차트 3.1.4의 SHA-256을 확인한 뒤 설치한다. 공식 아카이브에는 CSI 드라이버 차트 1.6.1도 들어 있다. 버전을 올릴 때는 새 공식 아카이브와 `scripts/aws/environment.py`의 고정 해시를 함께 갱신한다. [AWS 공식 차트 3.1.4](https://github.com/aws/secrets-store-csi-driver-provider-aws/releases/tag/3.1.4)

GPU를 끌 때 ECS worker도 비활성화하고, GPU 준비 확인 후 다시 활성화한다. 대기 중 작업은 GPU가 꺼진 동안 DB에 남으며 연결 실패로 소비하지 않는다.

### 선택 사항 — AWS GPU에서 카메라 원본 ZIP 처리

카메라 기능을 켜면 기존 g6.2xlarge의 GPU 한 장을 full AI 서버와 카메라 워커가 파일 잠금으로 공유한다. Spring은 `http://ai.<project>.internal:8791`로 요청한다. Fargate와 EKS 노드의 보안 그룹만 이 포트에 접근할 수 있다. 같은 ECS 태스크의 CPU 전용 RabbitMQ는 호스트 루프백 5673에서만 메시지를 받는다. 기본 구성에서는 카메라 포트, 큐, 카메라 디스크를 사용하지 않는다.

1. 전체 AI 서버와 카메라 실행 환경이 함께 들어 있는 `ai-server/Dockerfile.camera` 기반 이미지를 프로젝트 AI ECR에 digest로 등록한다. 카메라를 활성화한 동안 AI 이미지를 교체할 때도 이 구성을 사용한다.
2. 서울 프로젝트 계정의 Secrets Manager에 서로 다른 임의 값 `token`(API), `password`(RabbitMQ)가 담긴 JSON 비밀을 준비한다. 기본 AWS 관리 키를 사용한다. 설정에는 ARN만 넣는다. 기존 브로커 비밀번호를 바꿀 때는 RabbitMQ 사용자 비밀번호도 같은 값으로 갱신하고 관련 서비스를 재기동한다.
3. GPU 서브넷 `PublicA`와 같은 가용 영역에 전용 암호화 EBS를 준비한다. 태그는 `Project=<project>`, `Purpose=camera-ingest`다. 디스크 전체의 ext4 레이블은 `DS2L_CAMERA`, 디스크 루트의 `.ds2l-camera-project` 파일 내용은 프로젝트 이름(기본 `ds2l`)이어야 한다. 생성·포맷은 운영자가 새 전용 디스크에만 수행한다. 배포 스크립트는 기존 파일시스템과 마커를 읽기 전용으로 확인한 뒤 쓰기 모드로 다시 마운트한다. 기존 VESPA 업로드·시연 데이터 경로와 분리해 원본·중간 결과·결과 ZIP 및 브로커 상태를 보관한다. 모델 이미지·가중치가 차지하는 별도의 150 GiB 호스트 루트 디스크 공간, 작업당 카메라 볼륨 여유 공간도 확인한다.
4. 런타임을 종료한 상태에서 기존 운영자용 bootstrap에 아래 옵션을 지정한다. `CAMERA_BROKER_IMAGE`는 공식 RabbitMQ 4 Alpine(관리 UI 미포함)의 검증한 digest 또는 호환 사본이다. 이후 기존 `start` / `gpu-start`가 해당 설정을 사용한다.

```bash
python scripts/aws/environment.py bootstrap \
  --camera-secret "$CAMERA_SECRET_ARN" \
  --camera-volume-id "$CAMERA_VOLUME_ID" \
  --camera-broker-image "$CAMERA_BROKER_IMAGE"
```

`gpu-stop`과 `stop`은 기존 애플리케이션을 먼저 정지 준비 상태로 전환한다. 전용 볼륨의 종료 시 보존 설정을 확인하고 ECS 태스크가 모두 종료된 뒤 EC2를 정상 종료해 디스크 쓰기를 마친다. 다음 시작에서 동일 볼륨의 작업 체크포인트와 브로커 상태를 재사용한다. 카메라 기능을 해제하려면 전체 런타임 종료 후 `python scripts/aws/environment.py bootstrap --disable-camera`를 실행한다. 외부 EBS와 비밀은 운영자가 별도로 보관하며 중지 후에도 해당 요금이 발생한다. 디스크 백업은 운영자의 EBS 스냅샷 정책을 사용한다.

원본 ZIP은 S3 버전 관리 버킷에, 원본 라벨 JSON과 수정 이력은 DB에 저장한다. 환경 종료 시 DB는 스냅샷으로 보존한다. S3, 스냅샷, ECR 이미지에는 자동 삭제 정책이 없다. 최소 한 달 보관하며 30일 이후에도 자동 삭제하지 않는다. 저장된 데이터·이미지·스냅샷·비밀·DNS에는 서버 종료 후에도 요금이 발생할 수 있다. CloudWatch 진단 로그만 30일 보관한다.

EKS 제어 영역은 실행 중 시간당 요금이 발생한다. RDS 단순 정지는 7일 뒤 자동 시작되므로 `stop`은 보존·삭제 방식이다. 재시작에는 DB 복원, EKS 생성, 이미지 다운로드 및 GPU 모델 로딩 시간이 걸린다. GPU 캐시 디스크는 종료 시 제거되므로 다시 다운로드한다.

## 최초 준비

프로젝트 계정의 서울 CloudShell에서 실행한다. `bootstrap`은 영구 저장소와 배포 권한만 생성하며 GPU/DB/웹 서버를 켜지 않는다.

```bash
git clone --branch release-version https://github.com/DriveScene2Label-Team/DriveScene2Label.git
cd DriveScene2Label
python3 -m venv .venv-aws
source .venv-aws/bin/activate
pip install -r scripts/aws/requirements.txt
export AWS_REGION=ap-northeast-2
python scripts/aws/environment.py bootstrap
```

GitHub의 `production` Environment는 `release-version` 배포만 허용한다. Repository Variables:

| 이름 | 값 |
|---|---|
| AWS_ROLE_ARN | bootstrap 출력의 role |
| AWS_DEPLOY_ENABLED | true |
| AI_BUILD_RUNNER | 선택: 모델 이미지 빌드용 충분한 디스크를 갖춘 runner label |
| AI_CODEBUILD_PROJECT | ds2l-camera-build. 카메라 AI 이미지의 서울 CodeBuild 프로젝트 |

장기 AWS access key를 GitHub Secrets에 넣지 않는다. OIDC subject는 이 저장소의 immutable owner/repo ID와 `production` environment에 정확히 제한된다. 해당 저장소가 재생성되면 OIDC subject를 다시 확인해야 한다.

`release-version`으로 PR을 머지하거나 커밋을 push하면 `Release images and deploy ECS + EKS`가 자동 실행된다. 공통 CI를 통과한 뒤 변경된 구성 요소의 이미지만 빌드한다. 프런트엔드·Spring 변경은 앱, `ai-server/`·`embedding/clip_core.py` 변경은 카메라 기능을 포함한 AI 이미지를 발행한다. 배포 workflow와 공통 빌드 설정이 바뀌면 둘 다 검사하고 발행하며, 문서만 바뀐 경우 이미지 빌드는 생략한다.

앱은 CI에서 검증한 프런트엔드와 API JAR를 그대로 패키징한다. AI는 `AI_CODEBUILD_PROJECT`가 있으면 서울 CodeBuild에서 해당 커밋을 빌드하며, 없으면 충분한 디스크를 갖춘 `AI_BUILD_RUNNER`가 필요하다. AI 빌드는 별도 CodeBuild 사용료와 ECR 저장비가 발생한다. `requirements.txt`·`requirements-vespa.txt`는 고정한 AI base image와 일치해야 하므로 과학 연산 의존성을 바꿀 때는 base도 함께 갱신해야 한다.

같은 workflow의 수동 실행도 유지한다. `component=all`은 앱과 AI 모두, `app`·`ai`는 선택한 구성 요소만 재발행한다. 자동 실행의 AI 이미지는 `Dockerfile.camera`를 사용한다. 모든 선택 이미지의 빌드가 성공한 뒤 AI → 앱 순서로 발행하며, 배포 실행을 순서대로 처리해 오래 걸린 이전 빌드가 새 버전을 덮어쓰지 않도록 한다.

서울 `Running On-Demand G and VT instances` quota(`L-DB2E81BA`)가 **8 vCPU 이상**이어야 GPU를 켤 수 있다. 인스턴스 유형 제공 여부와 실제 용량은 다르므로 용량 부족 오류는 별도로 처리해야 한다.

## 켜기·끄기

GitHub Actions에서 **AWS environment → Run workflow → `release-version`**을 선택한다. [워크플로 열기](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/aws-environment.yml)

| action | 동작 |
|---|---|
| status | 리소스·스택·복구 상태와 GPU 한도 조회. 웹이 기동되면 `recovery.public_url`에 팀 로그인 주소가 표시된다. |
| start | `park` 후에는 같은 RDS와 GPU를 재가동(`gpu=true`)하고 EKS·Fargate 앱·기존에 활성화한 웹·ALB를 다시 만든다. `stop` 후에는 스냅샷으로 DB를 복원한다. |
| park | 쓰기를 막고 진행 중인 작업을 마친 뒤 같은 GPU EC2·루트·카메라 EBS와 RDS를 보관한다. GPU·DB 인스턴스는 정지하고 웹·ALB·앱·EKS 스택은 제거한다. |
| stop | 쓰기 차단, 실행 작업 종료 대기, 스냅샷·복구 기록 확인 후 DB 인스턴스·GPU 루트 및 런타임 전체 제거. 별도의 카메라 EBS는 보존한다. |
| gpu-pause / gpu-resume | 웹과 DB를 유지한 채 같은 GPU EC2를 정지·재가동한다. 모델 이미지와 캐시는 루트 EBS에 남는다. |
| gpu-start | 공유 GPU만 생성하고 CLIP 로딩 확인 |
| gpu-stop | 작업 종료 대기 후 GPU 호스트와 루트 EBS를 삭제하고 앱 쓰기를 재허용한다. 웹과 DB는 유지한다. |
| web-start | 실행 중인 ECS 앞에 팀 로그인 필수 HTTPS 주소 생성. 이후 start에서 함께 복원 |
| verify | 두 환경에서 실제 브라우저 라벨 업로드·수정·저장·다운로드 및 ZIP 업로드/API 다운로드 검사. restore_check=true면 이전 문서와 ZIP의 복구 여부만 확인 |

GPU 승인 전에는 `start`에서 `gpu=false`를 선택해 업로드·수정·저장·다운로드를 검증할 수 있다. 자동 라벨과 임베딩은 GPU가 준비된 뒤 검증한다. `/health`는 CLIP 로딩 상태다. VESPA 실제 추론 성공 여부는 유효한 업로드 데이터셋으로 작업을 실행해 별도 확인해야 한다.

push는 테스트·Docker 빌드·ECR 업로드 후 **이미 실행 중인** 환경만 배포한다. 환경이 꺼져 있으면 이미지 digest만 S3 control manifest에 기록한다. push로 누락된 서버를 생성하지 않는다. 한쪽만 실행 중인 불완전 상태면 자동 복구 대신 오류를 내며 수동 start/stop으로 복구한다.

`park` 또는 `gpu-pause` 상태의 AI도 새 digest만 기록한다. 다음 `start`·`gpu-start`·`gpu-resume`에서 저장된 최신 이미지를 적용하고 건강 상태를 확인한 뒤 worker를 활성화한다. 기존 GPU 갱신은 현재 AMI와 EC2·EBS 식별자를 보존하며, 호스트나 디스크를 바꾸는 CloudFormation 갱신을 거부한다. 따라서 코드 머지는 꺼둔 GPU나 DB를 자동으로 켜지 않는다. 이미지 발행 성공과 실제 서버에서의 새 버전 실행은 Actions 요약과 `AWS environment → status`로 구분한다.

`park` 후에는 웹 주소가 사라진다. 다시 `start`한 뒤 `status`에서 새 주소를 확인한다. 보관 중 EBS와 RDS 저장 요금은 월 환산 $19.22이며 ECR·S3·백업·비밀 등의 비용이 더해진다. [운영 방식별 서울 비용](seoul-camera-labeling.md#사용-시간별-차이)

**7일 뒤 자동 기동하는 RDS**는 영구 스택 `ds2l-park-guard`가 30분마다 확인한다. `parked` 상태이고 보관한 DB의 물리 ID가 일치하며 DB가 `available`이면 기존 운영 잠금을 얻고 세 조건을 다시 확인한 뒤 정지를 요청한다. 관리자가 `start`를 실행하면 DB를 깨우기 전에 상태를 `starting`으로 기록한다. 이후에는 다음 `park`까지 자동 정지가 적용되지 않는다. 기동과 다음 점검·정지 사이에는 짧은 DB 사용료가 붙을 수 있다. [RDS 정지 정책](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html)

새 환경에서는 프로젝트 관리자의 `bootstrap`이 이 스택도 설치한다. 기존 환경에서는 같은 관리자 역할로 `python scripts/aws/environment.py install-park-guard`를 한 번 실행한다. `status`의 `stacks.park-guard`에서 설치 여부를, CloudWatch의 `/aws/lambda/ds2l-parked-rds-guard`에서 각 점검 결과를 확인할 수 있다. Lambda는 DB 로그인 없이 서울의 지정된 DB에 대한 RDS 상태 조회·정지 API만 사용한다.

장기 종료인 `stop`은 다음 순서를 지킨다.

1. 토큰으로 보호된 내부 운영 API가 DB 공통 maintenance gate를 켠다. 신규 업로드·수정·작업 생성을 막고 다운로드는 유지한다.
2. 모든 앱 프로세스의 진행 중 쓰기와 DB의 RUNNING 작업이 0이 될 때까지 기다린다. 시간 초과나 확인 실패면 DB를 삭제하지 않는다.
3. 공개 게이트웨이와 ALB, ECS/EKS 앱과 GPU를 제거하고 암호화 수동 DB 스냅샷을 생성한다.
4. 스냅샷이 `available`이고 이 DB에서 생성됐는지 확인한다. S3의 버전 관리되는 복구 기록을 저장하고 다시 읽어 확인한다.
5. 검증이 모두 성공한 경우에만 DB를 삭제한다. 이어 EKS 노드·클러스터를 제거하고 남은 실행 리소스를 검사한다.

스냅샷 생성·검증·S3 기록 중 하나라도 실패하면 DB 삭제를 호출하지 않는다. 실패 시 쓰기가 차단된 상태가 유지될 수 있으므로 원인을 해결한 뒤 start/stop을 다시 실행한다. `foundation` 삭제는 lifecycle 도구가 거부한다. DB CloudFormation 리소스도 `Retain`이므로 실수로 스택만 지워도 DB가 자동 삭제되지 않는다.

GitHub 배포와 lifecycle은 같은 concurrency group과 `queue: max`, S3의 조건부 쓰기 잠금을 공유한다. 자동 재정지 Lambda의 잠금은 최대 120초다. 수동 작업은 이 잠금이 풀리기를 기다리고, 만료됐으면 읽은 ETag로만 인수한다. GitHub 배포·운영 작업의 잠금은 자동 만료되지 않는다. 해당 실행이 종료됐고 스냅샷·스택 상태를 확인한 관리자가 `control/lock.json`을 조건부 갱신해 `{"owner":null}`로 복구한다.

## 팀 로그인과 외부 HTTPS 주소

현재 접속 주소는 `status`의 `recovery.public_url`을 확인한다. 2026-11-09 서울 검증에서는 nuScenes `scene-0061`의 39개 프레임과 팀 로그인 리디렉션·최초 비밀번호 변경 화면을 확인했다.

최초 관리자가 갱신된 `bootstrap`을 적용한 뒤 `AWS environment → web-start`를 실행한다. `status`의 `recovery.public_url`이 실제 외부 접속 주소다. Express Mode가 AWS 도메인과 TLS 인증서를 제공하므로 도메인 구매와 로컬 터널이 필요 없다. `/scenes`에서 씬을 탐색하고 `/labels`에서 파일 업로드·편집·수정본 저장·다운로드를 사용한다. 새 방문은 최신 업로드 데이터셋을 선택하고 기존 dataset 링크는 보존한다.

Cognito는 관리자 생성 계정만 허용하며 `team` 그룹 회원만 프록시를 통과한다. 코드 교환에는 PKCE와 nonce를 사용하고, 로그인 쿠키는 Secure·HttpOnly·SameSite=Lax다. DB·S3·GPU는 공개하지 않는다. `/ping`은 앱 데이터가 없는 상태 확인 경로다. 그룹에서 제거한 사용자의 기존 세션은 갱신/만료 시 차단되므로 긴급 접근 회수 시 Cognito 계정 비활성화와 프록시 세션 키 교체를 함께 검토한다.

프로젝트 관리자 자격 증명으로 팀 계정을 만든다. 아래 명령은 이메일을 보내지 않으며 임시 비밀번호를 터미널에 출력하지 않는다. 파일은 저장소 밖에 생성하고 본인에게만 전달한다. 첫 로그인에서 사용자가 비밀번호를 변경한다.

```bash
python scripts/aws/team_user.py TEAM_USERNAME --credentials-file /secure/local/path/team-login.txt
```

인증 프록시는 `oauth2-proxy v7.15.5`의 검증한 이미지 digest를 고정한다. 앱 자체에 비밀번호 처리 코드를 추가하지 않기 위해 사용한다. 인증 client secret과 쿠키 키는 Secrets Manager에서 주입한다. `stop` 뒤 `start` 시 OAuth client/callback을 다시 구성하며, 재생성된 서비스의 URL은 `status`에서 확인한다. 코드 push는 꺼진 공개 게이트웨이를 켜지 않는다. 실행 중 ALB와 프록시 비용이 추가된다.

`cfn-lint` 및 `infra/aws/security.guard`로 비공개 S3·암호화 DB·관리자 초대 전용 계정을 검사했다. 이는 전체 보안 감사가 아니다. 현재 계정에 별도 CloudTrail trail은 없으며 장기 감사 로그 보관은 별도 구성 사항이다.

## 관리자 PC에서 직접 접속

앱·DB·GPU의 직접 인터넷 인바운드 포트는 열지 않는다. 공개 접속은 로그인 게이트웨이를 사용한다. 아래 터널은 관리자의 진단용이며 팀원에게 배포 주소로 안내하지 않는다. NAT Gateway는 생성하지 않는다. EKS API는 IAM 인증을 요구한다.

EKS 노드, ECS 앱, GPU 호스트의 서울 리전 S3 트래픽은 두 애플리케이션 서브넷이 공유하는 경로표의 S3 게이트웨이 엔드포인트를 이용한다. 접근 권한은 기존 IAM·버킷 정책으로 관리한다. 엔드포인트 연결 시 이미 열려 있는 S3 연결이 끊길 수 있으므로 업로드 및 컨테이너 이미지 다운로드가 끝난 뒤 처음 적용한다. [AWS S3 게이트웨이 엔드포인트](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)

PC에 AWS CLI, Session Manager plugin, kubectl을 설치하고 bootstrap에 사용한 프로젝트 관리자 역할의 단기 자격 증명으로 로그인한다. 해당 실제 IAM 역할 ARN을 확인해 EKS 운영자 Access Entry로 등록한다. 사람의 역할을 GitHub OIDC 역할로 가장하지 않는다. 다른 팀원은 별도 EKS Access Entry와 SSM 권한이 필요하다.

ECS 접속은 실행 중 EKS CPU 노드 ID를 대상으로 SSM remote-host 포트 전달:

```bash
aws ssm start-session --region ap-northeast-2 --target i-CPU_NODE_ID \
  --document-name AWS-StartPortForwardingSessionToRemoteHost \
  --parameters '{"host":["app.ds2l.internal"],"portNumber":["8080"],"localPortNumber":["18080"]}'
```

브라우저에서 `http://127.0.0.1:18080/labels`를 연다. EKS는 허가된 역할로:

```bash
aws eks update-kubeconfig --region ap-northeast-2 --name ds2l-eks
kubectl -n drivescene port-forward service/backend 18081:8080 --address=127.0.0.1
```

`http://127.0.0.1:18081/labels`에서 같은 문서·수정 이력이 보이는지 확인한다. Secrets Manager는 앱 DB 자격 증명과 운영 토큰을 제공한다. EKS는 Pod Identity + CSI로 파일 마운트하며 일반 Kubernetes Secret에 비밀번호를 복사하지 않는다. DB 연결은 CA 인증서와 `sslmode=verify-full`로 검증한다.

## 검증과 현재 기능 범위

2026-11-09 서울에서 [CPU 환경 start](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/runs/42595122060)와 [ECS/EKS 실제 UI·원본 ZIP 검증](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/runs/42595393497)이 성공했다. 같은 이미지 digest를 확인하고 양쪽 브라우저에서 라벨 수정본 저장·재조회·다운로드를 검사했으며, 두 환경에서 원본 라벨과 ZIP 해시가 일치했다. [공개 게이트웨이 추가 릴리스](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/runs/42603725024)의 검사·이미지 발행·앱 배포도 성공했다.

2026-12-02 서울 L4에서는 카메라 원본 ZIP으로 UniDepth·DROID-SLAM·VESPA를 차례로 실행했다. 작업 #3에서 8개 프레임·17개 박스가 저장됐으며 Fargate와 EKS에서 좌표까지 같은 결과를 조회했다. [입력과 단계별 실측](seoul-camera-labeling.md#vpc와-실측)

GPU의 `ai.ds2l.internal`은 Cloud Map 서비스와 `AWS::ServiceDiscovery::Instance`로 관리한다. Cloud Map이 소유한 DNS 영역에 Route 53 레코드를 직접 쓰면 거부되므로 해당 방식은 사용하지 않는다. GPU 생성 시 현재 사설 IP를 등록하고 제거 시 등록도 해제한다. 배포 역할은 이 AI 서비스에 대한 등록·해제 권한만 갖는다. 공개 게이트웨이는 ECS가 반환하는 보안 그룹 ARN에서 그룹 ID를 추출하고, secret 갱신 후 시작한 새 배포가 성공했는지 확인한다.

```bash
python -m unittest discover -s scripts/aws/tests -v
python infra/aws/templates.py
cfn-lint build/cloudformation/*.json
bash gradlew test
```

CI는 백엔드, 프런트엔드, 업로드/라벨 브라우저 흐름, AI 업로드 계약, Docker 빌드 및 종료 안전장치를 검사한다. 실제 AWS 확인은 ECS와 EKS 양쪽에서 업로드 → 수정 → 수정본 저장 → 다운로드, stop/start 후 동일 원본·수정 이력 유지, off 상태 push 후 리소스 미생성을 검증한다.

`verify`는 저장소의 테스트 metadata와 합성 미디어로 작은 nuScenes ZIP을 만들고 양쪽 앱에 올린다. 다운로드 SHA-256과 라벨 원문·revision을 S3 `control/verification.json`에 기록해 재생성 뒤 대조한다. 이 합성 ZIP은 저장·복구 검사용이며 GPU 추론 검사용 데이터가 아니다. 검사 문서는 실제 DB에 남는다.

라벨 JSON, nuScenes 아카이브, 보정값과 촬영 시각을 포함한 카메라 원본 ZIP을 업로드할 수 있다. 카메라 원본은 전용 워커가 켜져 있어야 한다. 아카이브 최대 크기는 5,000,000,000바이트이며 압축 해제 한도 기본값은 8GiB다. Fargate에는 임시 공간 40GiB를 지정했다. 배포 및 web-start에서는 ALB idle timeout과 로그인 프록시의 `OAUTH2_PROXY_UPSTREAM_TIMEOUT`을 600초로 맞춘다. 라벨 JSON 업로드·수정·다운로드는 GPU 없이 사용할 수 있다. [라벨 편집 형식](label-editing.md) · [카메라 원본과 자동 라벨링](seoul-camera-labeling.md)

참고: [EKS 요금](https://aws.amazon.com/eks/pricing/), [RDS 정지 후 재시작](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html), [Secrets Manager Pod Identity](https://docs.aws.amazon.com/secretsmanager/latest/userguide/ascp-pod-identity-integration.html), [GitHub OIDC](https://docs.github.com/en/actions/reference/security/oidc).
