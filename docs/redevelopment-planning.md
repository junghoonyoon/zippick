# 재건축 도시계획 규제 엔진

## 기존 흐름과 변경 범위

단지 식별은 `real_estate_search.py`와 `budget_candidates.py`의 단지 목록과 지번 매칭을 사용합니다. `collect_reconstruction_planning.py`에서 수집한 토지이음 자료는 `reconstruction_planning_records.json`을 거쳐 `apartment_reconstruction.py`와 `renewal_regulatory_assessment.py`에 들어갑니다. 현행 용도지역 검증에는 해당 경로와 기존 대표필지 자료를 사용합니다. 대표 지번만 확인됐으면 새 API와 화면에도 대표 지번이라고 표시합니다.

`search_server.py`의 리포트와 재건축 상세 응답에 `reconstructionConditions.redevelopmentPlanning`을 추가했습니다. `real-estate-search.html`은 기존 재건축 영역 안에서 이 정보를 보여줍니다. 기능을 켜면 단지 리포트·재건축 새로고침·입지 조회·후보가 같은 계획 평가를 사용합니다. 사업시행 인가 등 사업 확정 용적률, 공식 조건부 최대 용적률, 공식 상한 용적률 순으로 선택해 현재 용적률과 비교합니다. 단지 전체의 공간 자료와 사업 조회 양쪽에서 별도 계획이 없음을 확인한 경우에는 용도지역의 법령상 최대 용적률로 평가합니다. 필지나 고시 매칭이 불완전하면 `needsReview`를 반환하고 별점을 보류합니다. 비교 자료가 있으면 건폐율을 반영해 사업성 참고 별점을 표시합니다. 이 별점은 건축 여건의 참고값입니다. 리포트 제목은 확인된 공식 재건축 단계와 선택 평형의 가격 판단을 함께 표시합니다. 리포트의 5점 매수 판단은 정비구역 지정 수준 이상의 공식 단계와 검증된 건축 여건을 바탕으로 별도 가점을 계산합니다. 인가 용적률은 인가 자료와 기존 용적률이 같은 사업 범위로 검증된 경우에 한해 가점에 사용합니다. 조건부 검토 단지의 건축 여건이 좋으면 두 가격 판단이 엇갈려도 0.5점을 더합니다. 공식 단계도 확인되고 평균 비교 가격이 평소 수준 이하이면, 최근 한 건이 비싸거나 거래 표본이 작아도 최대 1점을 더하고 가격 주의를 제목에 표시합니다.

## 구현한 단계

- Phase 1. SHP 변환, 단지 폴리곤·필지 합집합·대표 위치 매칭, 조회일과 출처가 있는 API와 리포트를 구현했습니다. EPSG:5179에서 면적을 계산합니다. 경계 접촉과 대표 위치 추정은 확정 매칭에서 제외합니다.
- Phase 2. 고시와 규칙 레지스트리, 외부 추출 후보 JSON 입력, 사람의 검증·반려와 감사 기록을 구현했습니다. 검증된 종상향, 용적률 종류, 높이, 건폐율, 공공기여를 각각 표시합니다. AI 호출은 연결 전입니다.
- Phase 3. 정비계획 확정 용적률, 조건부 용적률, 별도 제약, 부분 변경과 충돌을 분리했습니다. 같은 번호의 단지라도 지번 등 식별 정보가 바뀌면 이전 매칭을 사용하지 않습니다. 재실행 시 같은 버전은 그대로 두고, 바뀐 규칙이나 경계와 연결된 단지 수를 집계합니다. 확정 사업 용적률은 공식 계획값으로 반환합니다. 사업비와 공급 수입이 미검증이면 수익성 평가는 보류합니다. 주기 실행은 아직 설정하지 않았습니다.

## 저장 구조와 갱신

별도 DB 마이그레이션은 없습니다. 버전별 입력 원본과 배치 결과를 분리합니다. 입력에는 원본 경계와 좌표계, `areas`, `complexes`, `documents`, `rules`, `reviewLog`가 들어갑니다. 출력은 기존 공용 자료에 추가되는 `redevelopment_planning.json`입니다. 아래 네 집합을 ID 기반으로 읽습니다.

| 집합 | 저장 내용 |
| --- | --- |
| `planningAreas` | 구역 ID, 유형, 부모 구역, 유효기간, 경계 출처와 기준일 |
| `planningDocuments` | 고시번호, 발행기관, 고시일·시행일, 원문, 변경 고시 연결 |
| `planningRules` | 구역별 규칙, 검증 상태, 적용 범위, 조건, 공식 근거 |
| `complexPlanningMatches` | 전체 단지 식별값, 중첩률, 매칭 방식, 단지 경계 출처와 기준일 |

배치 작업은 Shapely의 STRtree로 교차 후보를 찾습니다. 서버는 매칭을 다시 계산하지 않고, 파일이 교체되면 새 버전을 읽습니다. 저장은 파일 잠금과 원자적 교체를 사용합니다. 로컬 복제 모드는 공용 원본을 읽습니다. 새 자료가 먼저 검증되기 전에는 기존 버전이 유지됩니다. 오래된 경계 자료는 참고 중첩을 표시할 수 있고, 적용 규칙으로는 평가하지 않습니다. 기준일 180일은 집픽 기존 필지 경계 평가와 맞췄습니다.

입력 예시는 [격리 검수 파일](../tests/fixtures/redevelopment_planning_manifest.json)에 있습니다. `complexes` 행에는 `apartmentId`, `province`, `district`, `legalDong`, `jibun`을 모두 넣습니다. `id`는 집픽의 `apartmentId`와 같아야 합니다. `parcel_union`에는 필지별 `geometry`, `crs`, 확인된 경우 `pnu`를 넣습니다. 누락 없는 단지 경계를 원본으로 대조한 후에만 `completeBoundaryVerified`를 설정합니다. 하위 구역에는 `parentAreaId`를, 세부구역·필지 규칙에는 각각 해당 구역 ID·PNU를 `scopeId`로 넣습니다. 개별 단지 규칙에는 `complexId`가 필요합니다.

## 실행

먼저 기존 공간 라이브러리를 준비합니다.

```sh
.venv/bin/python -m pip install -r requirements-future-transformation.txt
ZIPPICK_DATA_MODE=isolated PYTHONPATH=pipeline .venv/bin/python -m redevelopment_planning_import build \
  tests/fixtures/redevelopment_planning_manifest.json --output /tmp/zippick-planning-example.json
PYTHONPATH=pipeline .venv/bin/python -m pytest -q tests/test_redevelopment_planning.py
```

SHP는 압축을 해제하고 같은 이름의 SHP·SHX·DBF·PRJ를 함께 둡니다. 아래 컬럼명은 예시입니다. 실제 DBF를 보고 지정합니다. 변환 결과의 구역 상태는 `unknown`이고, 지정 상태와 유효기간은 공식 고시를 확인한 후 설정합니다. `build`의 `--areas-from`은 변환한 구역 배열을 추가로 읽습니다.

```sh
PYTHONPATH=pipeline .venv/bin/python -m redevelopment_planning_import convert-shp /path/to/areas.shp \
  --id-field BND_ID --name-field BND_NAME --jurisdiction-field SGG \
  --area-type district_unit_plan --as-of 2026-11-11 \
  --source-url 'https://www.eum.go.kr/web/op/sv/svItemDet.jsp?dataCd=005&dataTypeCd=SHP' \
  --output /tmp/zippick-planning-areas.json
```

`stage <manifest> <후보배열.json>`은 검증 표시를 제거하고 후보로 저장합니다. 고시 문서의 상태를 원문에 근거해 `verified`로 확인하고, 규칙의 페이지 또는 조항과 시행일을 입력한 뒤 아래 명령을 사용합니다. 검증은 저장소 또는 배치 실행 권한이 있는 사람이 수행합니다. 규칙의 조건 설명은 필수이며, 대상 단지나 사업이 실제로 충족했음을 확인한 조건만 `verified: true`로 기록합니다.

```sh
PYTHONPATH=pipeline .venv/bin/python -m redevelopment_planning_import review /path/to/manifest.json \
  RULE_ID verified --reviewer '검증자' --review-date 2026-11-22 --reason '원문 조항과 대상 도면 대조'
```

로컬 메인 서버(루프백 포트 8766, 공용 데이터 복제본)는 재시작할 때 계획구역 기능을 기본으로 켭니다. 명시적으로 끄려면 `ZIPPICK_REDEVELOPMENT_PLANNING=0`을 지정합니다. 다른 환경에서 계획구역 검수가 필요하면 `ZIPPICK_REDEVELOPMENT_PLANNING=1`로 실행합니다. 시험 자료를 설치할 때는 `ZIPPICK_DATA_MODE=isolated`에서만 `build … --publish`를 사용합니다. 예시 ID인 `planning-fixture-001`은 테스트에서 사용하며 집픽 단지 목록에는 없습니다. 실제 보고서 검수는 격리 환경에서 카탈로그 단지에 테스트 경계를 연결해 진행합니다.

운영 공용 원본의 발행은 승인 후 검증된 전체 입력 묶음에서 `build … --publish`로 수행합니다. 입력 묶음과 출력 버전을 별도로 보관합니다. 롤백은 환경변수를 끄고 재시작하거나, 검증된 이전 입력 묶음을 `build … --publish --restore-older`로 복원하는 방식입니다.

## 공식 자료 검증 범위

- 전체 카탈로그 매칭은 [연속지적도](https://www.data.go.kr/data/257550/linkedData.do), [토지이음 지구단위계획 도형](https://www.eum.go.kr/web/op/sv/svItemDet.jsp?dataCd=005&dataTypeCd=SHP), 서울·경기에서 확보한 정비구역 참고 경계를 사용합니다. 배치에서 확인한 대표 필지 중첩은 검토 후보로 남깁니다. 단지의 전체 필지가 확정됐는지와 계획 적용 여부는 고시·건축물대장 자료를 대조해 확인합니다.
- [하안주공 4단지 검증 입력](../data/redevelopment_planning/haan4.json)은 하안동 651번지(`41210100007468`)에 한정합니다. 총괄표제부의 1,346세대와 관련 지번 0건을 확인했습니다. 연결된 연속지적도 면적은 약 46,927.35㎡, 2024년 결정조서의 651번지 면적은 46,928.2㎡입니다. 대장의 대지면적은 47,189㎡이므로 용적률 분모를 새로 계산하지 않습니다. GIS 경계의 약 0.10㎡ 차이는 2024년 지번조서와 2025년 결정도에 따라 전체 651번지 범위로 대조했습니다.
- 하안3·4 특별계획구역의 종상향은 세부개발계획 수립과 상향 면적의 8% 이상 공공기여를 전제로 합니다. 제3종 계획 기준은 기준 220%, 허용 250%, 상한 280%, 중첩 330% 이하입니다. 2025년 제122호 본문은 정비구역과 사업시행자 지정에 관한 고시이며 확정 사업 용적률 수치를 싣지 않았습니다. [2024년 지구단위계획 결정조서](https://www.gm.go.kr/pt/user/bbs/BD_selectBbs.do?q_bbsCode=2571&q_bbscttSn=20240318100651139) · [2025년 지정 고시](https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=611908)
- [하안주공 8단지 검증 입력](../data/redevelopment_planning/haan8.json)은 고층·저층이 공유하는 하안동 260 대표 필지를 하안8 특별계획구역과 연결합니다. 2024년 결정조서 17·40~42쪽에서 기준 220%, 허용 250%, 상한 280%, 중첩 330% 이하를 대조했습니다. 광명시 공고 제2026-654호는 정비계획 주민공람안입니다. 사업 확정 용적률은 확인 전으로 표시합니다.
- [하안주공 나머지 단지 검증 입력](../data/redevelopment_planning/haan_remaining.json)에서 공식 고시의 필지·계획 조서를 대조했습니다. 13단지 광명시 필지의 기준·허용·상한은 200%·220%·250%입니다. 1~12단지의 확인된 광명시 필지에는 220%·250%·280%·조건부 최대 330%를 적용합니다. 5·9·10·11·12단지의 2025년 지정 고시는 사업 범위와 계획 세대수의 근거입니다.
- 원문 자동 탐색과 PDF·HWP 추출 연결, 제공처별 이용조건 확인, 실제 특별법·역세권 규칙 등록이 남아 있습니다. 용적률 참고 별점과 사업비·분양 수입 평가는 별개입니다.


## 통합사업과 로컬 리포트 검수

입력의 `project_membership` 규칙은 정비사업 고시와 필지 또는 단지 식별자를 연결합니다. 해당 범위와 원문이 검증된 경우에만 사업 ID, 단독·통합 범위, 고시 당시 사업 전체의 계획 세대수를 반환합니다. 통합사업 전체 물량을 단지별로 나누지 않습니다. 고시 후보와 반려 기록은 입력 작업 파일에 보관하며, 배치가 만드는 조회용 DB에는 검증된 규칙만 등록합니다. 실제 고시는 원문 SHA-256도 필요합니다.

기능을 켠 로컬 복제 서버는 공용 계획 DB를 우선합니다. 공용 계획 DB가 아직 없을 때 아래 명령으로 생성한 로컬 검수 DB를 읽습니다. 다른 공용 자료는 기존 경로를 사용합니다.

```sh
PYTHONPATH=pipeline .venv/bin/python -m redevelopment_planning_import build \
  data/redevelopment_planning/haan4.json \
  --supplement data/redevelopment_planning/haan7.json \
  --supplement data/redevelopment_planning/haan8.json \
  --supplement data/redevelopment_planning/haan_remaining.json \
  --output pipeline/cache/redevelopment_planning.reviewed.json
REAL_ESTATE_PORT=18770 ZIPPICK_REDEVELOPMENT_PLANNING=1 .venv/bin/python pipeline/search_server.py
```

`reconstructionConditions.redevelopmentPlanning.planning`의 `far`는 기준·허용·상한·조건부 최대·사업 확정값을 구분합니다. `project`는 사업 전체 범위입니다. `decisionTrace`는 매칭 구역, 적용 규칙, 이전 계산의 기준, 폴백 사용 여부와 검토 사유를 반환합니다. 확정 사업 용적률의 확인 상태와 참고 별점 기준의 확인 상태(`farReviewStatus`)를 구분합니다. 단지 경계와 관련 계획의 검토가 끝나고 별도 계획이 없다고 확인된 1·2·3종 일반주거지역은 국토계획법 시행령 제85조의 최대 용적률(200%·250%·300%)을 기준으로 건축 여건 참고 별점을 계산합니다. 그 외에는 해당 수치를 현행 용도지역 참고값으로 보여줍니다. `zoningReferenceAssessment`에 평가 기준과 검증된 지역 조례를 따로 담습니다. 공식 계획의 용적률과 금융 계산은 각각 해당 근거를 따릅니다. 매수 판단에서는 이 비교를 단지 전체에서 확인한 경우에 한해 건축 여건 가점의 근거로 사용할 수 있습니다. 하안동 651은 2025년 제122호 1쪽의 3·4단지 통합 계획 4,119세대에 연결됩니다. 이 수는 사업계획인가 과정에서 바뀔 수 있으며 일반분양 수는 미확인입니다.

## 카탈로그 전체 필지 배치

공식 압축 파일은 원본 그대로 준비합니다. `--cadastre`는 제공 지역 수만큼 반복합니다. 배치는 카탈로그의 대표 PNU에 행정구역 개편 기록과 확인된 건축물대장 연결을 적용합니다. 단지 전체 경계가 검증된 사례와 참고 중첩 후보를 구분합니다. 감사 파일에는 입력 단지 수, 사용한 경계, 단지별 필지·매칭 구역·검증된 규칙 ID를 기록합니다.

```sh
PYTHONPATH=pipeline .venv/bin/python -m redevelopment_planning_batch \
  data/redevelopment_planning/haan4.json \
  --supplement data/redevelopment_planning/haan7.json \
  --supplement data/redevelopment_planning/haan8.json \
  --supplement data/redevelopment_planning/haan_remaining.json \
  --cadastre /path/to/AL_D002_11_20261108.zip \
  --cadastre /path/to/AL_D002_28_20261108.zip \
  --cadastre /path/to/AL_D002_41_20261108.zip \
  --plans /path/to/토지이음_지구단위계획.zip \
  --maintenance data/redevelopment_zones.geojson \
  --gyeonggi-maintenance data/living_area_metro_catalog.json \
  --audit /tmp/zippick-planning-catalogue-audit.json \
  --output pipeline/cache/redevelopment_planning.reviewed.json
```

## 고시 목록과 첨부 원문 대조

`python -m redevelopment_notice_batch`는 동일 버전의 `--snapshot`과 `--overlaps`에
토지이음 공식 목록 ZIP(`--index`), 이후 게시판 HTML 폴더(`--recent`), 기존 필지 근거
(`--register data/renewal_site_notices.json`)를 대조합니다. 목록 후보와 첨부 추출 결과가
있어도 적용 규칙은 생성하지 않습니다. `--originals` 입력은 고시 상세 URL별 첨부
배열이며 각 행에 `sha256`과 추출한 `text`를 담습니다. 이 입력은 검토 사유에만 사용합니다.

지번과 적용 범위를 직접 확인한 규칙은 `--reviewed data/redevelopment_planning/notice_review_20261125.json`처럼
검증 입력을 지정합니다. 이전 공간 배치와 PNU가 동일하고 규칙 엔진에서 적용되는 경우에만
설치합니다. `--output`과 `--audit`에 다른 로컬 출력 경로를 지정합니다. 복합용도 사업 전체의
인가 용적률은 `project_only`로 표시합니다. 동일 사업의 기존 용적률이 공식 자료에서 확인되면 두 용적률의 %p 차이로 사업성 참고 별점을 계산하고 적용 범위와 출처를 표시합니다. 지번이나 경계 확인이 필요한 리포트에는 네이버 지적편집도와 조회할 주소를 함께 제공합니다. 지도에서 확인한 지번을 공식 필지 경계 및 고시와 대조합니다.

### 재건축 자료 보류 전수 검수

`python -m audit_reconstruction_gaps --recap <건축HUB 총괄표제부 압축파일> --reference-month YYYY-MM --output <감사 JSON>`을 실행하면 공용 원본을 읽기 전용으로 유지하면서 개별 단지, 지번, 대장 범위를 대조합니다. `--jev-limit`으로 공공자료의 범위가 헷갈리는 표본에서 후속 조사 순서를 검토할 수 있습니다. Jev 응답은 자료 값, 공식 단계, 별점의 출처로 사용하지 않습니다.

대장에 용적률이 비어 있고 확인된 단지 전체의 대지면적과 용적률 산정용 연면적이 있으면 두 값으로 계산합니다. 두 면적의 범위가 다를 가능성이 남으면 리포트의 참고 계산에 근거와 수치를 표시합니다. 혼합 용도지역은 개별 법령상 최대치와 확인된 대표 필지 내 면적을 보여줍니다. 대표 필지의 면적 합과 단지 전체의 적용 용적률은 별도로 취급합니다.

용적률 참고 비교에서는 현재 면적 대비 증가율을 계산합니다. 증가율 10% 미만은 1점, 10% 이상은 2점, 25% 이상은 3점, 50% 이상은 4점, 100% 이상은 5점입니다. 재건축 카드와 종합판정은 같은 별점을 사용합니다. 단지 전체나 인가 사업 범위가 일치하면 4점부터 기존 종합 가점의 사업성 조건을 충족합니다. 건폐율은 참고 정보이며 추진 단계는 별도 가점 조건입니다. 가격 비교가 가능한 매수 보류 단지도 사업성이 4점 이상으로 확인되면 0.5점을 더합니다. 거래 1건의 참고 비교와 매수 보류에는 이 가점만 적용합니다. 추정 범위가 여러 등급에 걸치면 Jev가 공개 용적률 근거를 검토해 비교에 쓸 값을 고릅니다. 비교 용적률이 하나일 때는 현재 용적률의 대표 추정치도 검토합니다. 대표 필지의 과반 용도지역을 경계 도형에서 확인하면 해당 지역의 법령상 상한으로 참고 별점을 매깁니다. 공식 필지 면적과 대장이 일치하고 계획구역 중첩이 확인되지 않은 경우에도 이 참고 비교를 사용할 수 있습니다. 기준이 확인되지 않은 복수 용도지역은 상한과 증가율의 범위를 보여줍니다. 참고 별점은 재건축 카드에 표시하며 종합 가점에서는 제외합니다.

`python -m reconstruction_screening_jev <전수 감사 JSON>`으로 등급이 걸치는 사례를 모아 판정합니다. 개별 리포트는 새 증거만 재검토합니다. 이름·주소·계정 입력은 Jev 요청에 포함하지 않습니다.
