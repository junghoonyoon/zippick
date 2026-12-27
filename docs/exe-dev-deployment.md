# exe.dev 배포

배포 경로는 항상 아래 순서를 따른다.

```text
로컬 커밋 → GitHub origin/main 푸시 → exe.dev 배포
```

## 배포 명령

변경을 커밋하고 GitHub에 푸시한 뒤 저장소 루트에서 실행한다.

```bash
git push origin main
./scripts/deploy-exe-dev.sh
```

배포 스크립트는 다음 조건을 모두 확인한다.

- 현재 브랜치가 `main`인지
- 커밋되지 않은 변경이 없는지
- 로컬 `HEAD`와 GitHub `origin/main`이 정확히 같은지
- exe.dev가 GitHub에서 확인한 커밋과 배포 요청 커밋이 같은지

하나라도 다르면 배포하지 않는다. 로컬 파일을 exe.dev로 직접 복사하지 않는다.

## 서버 구성

- VM: `maesuhalkkayo.exe.xyz`
- GitHub 미러: `/home/exedev/zippick`
- 릴리스: `/home/exedev/apps/zippick/releases/<commit>`
- 현재 릴리스: `/home/exedev/apps/zippick/current`
- 서비스: `zippick.service` (사용자 systemd)
- 상태 확인: `http://127.0.0.1:8766/`

서버의 `설정.txt`, Python 가상환경, 런타임 캐시는 릴리스와 분리해 유지한다.
배포한 커밋의 `requirements-future-transformation.txt`로 공간 분석 패키지를 준비한 뒤 서비스를 다시 시작한다.
운영 검사는 온기지도 연결, 최신 단지 분석, 후보 종합점수 완료까지 확인한다.
`/api/status`의 `ready`는 유튜브 검색 자료 유무이며, 아파트 API 준비 상태와는 다르다.
상태 확인에 실패하면 이전 릴리스로 자동 복구한다.

## 운영 접속과 보안 알림

- 집픽 서비스 로그에는 요청 방식, 응답 코드, 기능 이름, 임시 출처 식별값을 남긴다. 알 수 없는 주소와 누락된 정적 파일은 같은 주소가 반복됐는지 확인할 임시 주소 식별값도 남긴다. 두 식별값은 UTC 날짜가 바뀌거나 서비스가 다시 시작되면 바뀐다. 로그에 요청 주소 원문, 검색·예산 입력, 리포트 ID, 인증값, IP 원문을 남기지 않는다.
- 같은 출처에서 등록되지 않은 주소를 10초 안에 30번 넘게 요청하면 그 출처의 미등록 주소 요청만 60초 동안 제한한다. 정상 주소에서 단지나 리포트를 찾지 못해 반환하는 404는 해당 제한에 포함하지 않는다.
- 짧은 시간에 미등록 요청이 몰리거나 관리자 인증 실패가 반복되면 경고를 남긴다. 관리자 이메일은 VM의 `~/.config/zippick/security.env`에 `ZIPPICK_SECURITY_ALERT_EMAIL`로 설정한다. 파일 권한은 0600으로 두고, 주소는 Git에 저장하지 않는다. 이메일에는 경고 종류, 시각, 건수만 보낸다. 같은 유형의 알림은 15분 동안 한 번만 발생한다.
- 배포 및 서비스 시작 기록에는 Git 커밋을 남긴다. 서비스 로그는 `journalctl --user -u zippick.service`에서, 배포 준비 결과는 `journalctl -t zippick-deployment`에서 확인한다.
- SSH 접속과 exe.dev 관리 명령은 [Look In](https://exe.dev/docs/look-for-agents)에서 확인한다. 수집 여부는 `ssh exe.dev look status`로 확인한다. Look In은 계정 또는 팀 단위로 동작한다.
