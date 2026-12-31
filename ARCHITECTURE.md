# 技術解説・データ収集と描写の仕組み（ARCHITECTURE）

本ドキュメントでは、「日本全国 地価・路線価マップ（1983〜2026年 変遷対応）」において、**どのような技術を採用し、どのようにデータを収集・加工し、ブラウザ上で描画しているか**を解説します。

---

## 1. システム全体像

バックエンドの地図タイルサーバやデータベースを持たず、**事前に生成したベクトルタイル（PMTiles 全13アーカイブ・合計 613.06 MiB）を GitHub Pages に静的配置し、ブラウザが HTTP Range リクエストで表示領域のタイルだけを取得して WebGL 描画する**完全サーバレス構成です。

```mermaid
flowchart TD
    subgraph Sources["1. オープンデータ収集"]
        MLIT["国土交通省 国土数値情報<br/>L01-26 地価公示 / L02-26 地価調査<br/>（林地除外後 46,606地点・1983〜2026年）"]
        OSM["OpenStreetMap (Geofabrik)<br/>japan-latest.osm.pbf<br/>（全国道路ネットワーク）"]
        A55["国土交通省 国土数値情報 A55-24<br/>都市計画 用途地域13種（47都道府県・1,214自治体）"]
        POP["総務省 e-Stat（1995〜2020実測）＋国交省 mesh500r6（2020〜2050推計）<br/>500mメッシュ人口（CC BY 4.0・528,991セル）"]
        N05["国土交通省 国土数値情報 N05-25<br/>鉄道時系列データ（1991〜2025年末・非商用限定）"]
        TOKYO["東京都主税局（CC BY 4.0）<br/>令和6基準年度 固定資産税路線価<br/>（東京23区・同梱PMTiles）"]
    end

    subgraph Pipeline["2. 前処理・空間補間・タイル生成（Python / Node.js）"]
        PTS["build_japan_points.py<br/>44年時系列抽出・林地除外・公式用途統一"]
        OUTP["build_japan_outperformers.py<br/>市区町村平均比＆順位算出（43,660地点）"]
        ROADS["extract_japan_roads.py ＋ enrich_roads_outperformers.py<br/>約453万路線抽出＋対数IDW＋過去比＋騰落差付与<br/>（z8 地理チャンク 77分割）"]
        ZON["build_japan_zoning.py<br/>用途地域抽出・横須賀市単位補正（59チャンク）"]
        POPB["build_japan_pop500m.py<br/>自治体境合算・JIS格子生成・10km/2km/500m 3階層"]
        RAIL["build_japan_railways.py<br/>路線スナップショット・廃線・再開業・原子駅スライス"]
        MVT["build_*_pmtiles.mjs → pack_*_pmtiles.py → split_for_github.py<br/>MVT化・層別/ズーム検証・道路7分割（100MB制限＆bounds同期）"]
    end

    subgraph Hosting["3. 配信（静的ホスティング）"]
        GHP["GitHub Pages / server.mjs<br/>public/（計 613.33 MiB < 1 GB）"]
        EXT["国土地理院（背景・検索API）<br/>国交省ハザードマップポータル（XYZタイル）"]
    end

    subgraph Browser["4. クライアント描写（MapLibre GL JS）"]
        PM["pmtiles.js<br/>HTTP Range 部分取得＋bounds絞り込み"]
        GL["MapLibre GL JS (WebGL)<br/>遅延読み込み＆GPU Style Expressions"]
        SVG["インラインSVGチャート<br/>地価最大44年推移＆人口55年推移（実線/破線）"]
    end

    MLIT --> PTS
    MLIT --> OUTP
    PTS --> ROADS
    OSM --> ROADS
    OUTP --> ROADS
    PTS --> MVT
    OUTP --> MVT
    ROADS --> MVT
    A55 --> ZON --> MVT
    POP --> POPB --> MVT
    N05 --> RAIL --> MVT
    MVT --> GHP
    TOKYO --> GHP
    GHP --> PM --> GL --> SVG
    EXT --> GL
```

---

## 2. 使用技術スタック

| 分類 | 技術・ライブラリ | 主な役割と選定理由 |
|---|---|---|
| **地図描写** | **MapLibre GL JS** (`v4.7.1`) | WebGL ベースのオープンソース地図エンジン。全国約453万路線規模のベクターデータを滑らかに描画でき、GPU 式（Style Expressions）で年代・騰落率・エリア騰落差・フィルタをタイル再取得なしで切り替えられるため採用。 |
| **タイル配信形式** | **PMTiles** (`v3.2.1`) ＋ **MVT** (Mapbox Vector Tiles, gzip) | 数万個のタイルを単一アーカイブに格納し、HTTP `Range` リクエストだけで表示範囲のタイルを取得可能。タイルサーバ不要で GitHub Pages 上で静的配信できる。 |
| **フロントエンド** | **Vanilla HTML / CSS / JavaScript**（単一ファイル [`public/index.html`](public/index.html)）＋ **インラインSVG** | フレームワーク・バンドラ不要の単一ファイル構成。推移グラフも外部チャートライブラリを使わず軽量インライン SVG で描画。 |
| **データ収集・補間** | **Python 3** ＋ `osmium` ＋ `pmtiles` | 巨大な OSM PBF（約2.4 GiB）のストリーミング解析に `pyosmium`、PMTiles の検証付き梱包・分割に公式 `pmtiles` パッケージを使用。 |
| **ベクトルタイル化** | **Node.js** ＋ `geojson-vt` ＋ `vt-pbf` ＋ `zlib` | GeoJSON / NDJSON をズームレベル別 MVT（Protocol Buffers）へ変換・gzip 圧縮し、層別/ズーム別マニフェストを生成。 |
| **背景・ハザード・検索** | **国土地理院タイル** / **国土交通省 ハザードマップポータルサイト** / **住所検索API** | 淡色・標準・白地図・航空写真の4種背景タイル、公式ハザードマップ（洪水・内水・高潮・津波・土砂災害）のXYZラスタタイル、全国駅名・地名検索に利用。 |
| **ホスティング / CI** | **GitHub Pages** ＋ **GitHub Actions**（[`.github/workflows/pages.yml`](.github/workflows/pages.yml)） | `main` ブランチへのプッシュ時に事前静的検証（インラインJS構文・必須PMTiles・`roads_manifest.json`/`ROAD_PART_BOUNDS`一致・100MB/1GB制限・0バイト拒否）を通過後、`public/` を自動デプロイ。ローカル検証用に suffix Range・`stream.pipeline`・`realpath` 防御対応の [`server.mjs`](server.mjs) を同梱。 |

---

## 3. データの収集・加工とライセンス制約

### 3.1 全国地価データ（46,606地点・最大44年分）
[`scripts/download_japan_data.py`](scripts/download_japan_data.py) で、国土交通省「国土数値情報」から 2026年版の公式データ（`Content-Length`・ZIPメンバー検証付き、旧年度への暗黙フォールバックなし）と日本 OSM PBF を取得します。

1. **地価公示（`L01-26`）**：25,565地点（毎年1月1日時点）
2. **都道府県地価調査（`L02-26`）**：21,041地点（原票 21,456地点のうち、価格単位が円/10a かつダミー自治体コード `xx900` の林地 `L02_001 == "020"` 415地点を除外）

[`scripts/build_japan_points.py`](scripts/build_japan_points.py) では、1983〜2026年の44年分（`L01_062`〜`L01_105`、`L02_056`〜`L02_099`）から以下を生成します：
- **公式用途コード優先分類**：`000`（住宅）／`005`（商業）／`009`（工業）／`003`・`013`（その他）。
- **1円精度保持**：`千円/㎡` 変換時に小数3桁（1円単位）を保持し、低価格帯の長期騰落率丸め誤差を排除。
- **前年比の欠損厳密化**：前年価格（`L01_104` / `L02_098`）が存在しない 825 地点は `r` 属性を省略し、横ばい（`0.0%`）と混同しないよう制御。
- **44年フル時系列（グラフ用）**：開始年 `hy` とカンマ区切り価格列 `h`（欠損年は空文字を保持し、SVGグラフでは破線で非連続を明示）。
- **9時点マイルストーン数値（GPU即時切替用）**：`p91`, `p96`, `p01`, `p06`, `p11`, `p16`, `p20`, `p21`, `p23`。

### 3.2 エリア騰落差データ（市区町村平均比・43,660地点）
[`scripts/build_japan_outperformers.py`](scripts/build_japan_outperformers.py) では、林地除外後の `L01-26`・`L02-26` について 5桁 JIS 自治体コード単位（母数3地点以上）で 2000 / 2010 / 2015 / 2020 → 2026年の「市区町村 全用途平均比（`da00..da20`）」「同用途平均比（`du00..du20`）」および同率順位（標準競技順位 `1, 1, 3`）を原票整数円から算出し、`public/tiles/japan_outperformers.pmtiles`（`z5〜z11`、38.34 MiB）を生成します。

### 3.3 全国道路ネットワーク（4,530,712路線）
Geofabrik の `japan-latest.osm.pbf` を [`scripts/extract_japan_roads.py`](scripts/extract_japan_roads.py) でストリーミング走査し、対象7種別（`trunk`, `primary`, `secondary`, `tertiary`, `unclassified`, `residential`, `living_street`）のうち実測地点から `1.6km` 以内の **4,530,712本** を抽出します。道路代表点には頂点密度や向き反転に不変（0-ULP 対称）な**累積距離による幾何学的延長中点**を使用します。

### 3.4 都市計画 用途地域13種（A55-24・全国47都道府県・1,214自治体）
[`scripts/build_japan_zoning.py`](scripts/build_japan_zoning.py) で国土数値情報 `A55-24`（CC BY 4.0・参考情報）の全47都道府県 GML を取得・抽出し、105,795ポリゴン（小数6桁精度・整数格子面積検証）を `public/tiles/japan_zoning.pmtiles`（`z8〜z13`、38.20 MiB）化しています。原本上で唯一容積率が 1/10 桁で収録されている横須賀市（`14201`・311件）のみ自治体限定で単位補正を適用しています。

### 3.5 全国 500mメッシュ人口（1995〜2050年 過去実測＋将来推計ハイブリッド）
[`scripts/build_japan_pop500m.py`](scripts/build_japan_pop500m.py) で、以下の2つのオープンデータを JIS X 0410 4次メッシュコード（9桁・約500m四方）単位で統合し、`public/tiles/japan_pop500m.pmtiles`（3,119タイル・59.56 MiB）を生成しています：
- **過去実測（1995〜2020年・5年毎6時点）**：総務省統計局「国勢調査 地域メッシュ統計（e-Stat：`T000752` / `T000386` / `T000387` / `T000609` / `T000847` / `T001101`）」× 全151一次メッシュ（計906 ZIP）。全6回とも全国合計人口が国勢調査公表値と1人単位で一致することを確認済み（※1995・2000年は基本単位区代表点集計のため、2005年以降と山間部等でセル分布が異なる旨を注記）。
- **将来推計（2020年基準・2025〜2050年）**：国土交通省「国土数値情報 500mメッシュ別将来推計人口データ（R6国政局推計・CC BY 4.0・JGD2011）」の全47都道府県 DBF を読み取り、自治体境で分割収録されている同一 `MESH_ID` のレコード（466,792行 → 465,895ユニークメッシュ）を合算して 2020〜2050年人口（`f20..f50`）を算出。65歳以上比率（`o25`, `o50`）は年齢別人口と同じ集計範囲の `PT00` を分母に算出し、秘匿元（`HITOKU='*'`）を含むセルは算出対象外として誤表示を防止しています。
- **3段階ズーム階層**：広域俯瞰の軽量化と都市部500mの無劣化表示を両立するため、`z5〜z6` は2次メッシュ約10km集計（`pop_macro`：4,376セル、東京z5タイル 147 KiB）、`z7〜z8` は約2km集計（`pop_coarse`：65,914セル）、`z9〜z11` は500mメッシュ本体（`pop500`：528,991セル、z12以降は矩形の無劣化オーバースケーリング）として格納。増減率は集計基準段差を避けるため実測同士（`p*`）または推計同士（`f*`）の同一基準内で算出しています。

### 3.6 時系列 鉄道路線・駅・廃線跡（N05-25・1991〜2025年末）
[`scripts/build_japan_railways.py`](scripts/build_japan_railways.py) で国土数値情報 `N05-25`（**非商用利用限定**・2025年末時点収録）から以下を生成し、`public/tiles/japan_railways.pmtiles`（`z5〜z13`、駅は `z8〜z13`、6.78 MiB）化しています：
- **路線スナップショット（1,050件）**：`N05_006` / `N05_010` / 同年新設移管の照合により全線廃止（39件）と一部区間廃止（46件）を判定。
- **廃線推定区間（106件）**：100m 細分化のうえ翌年営業線と 120m 超離れた 400m 以上の区間を抽出。同一路線・関連IDの再開業区間（可部線 2017年等）には終了年 `re` を付与し、再開業年以降は自動で非表示化。
- **重複排除済み原子駅スライス（11,824件／10,172クラスタ）**：`N05_006` の重複改称期間（羽田空港第1・第2ターミナル等）を自動修復し、決定論的クラスタリング（重心400m・最大直径500m上限）と連続営業期間単位の改称・廃止イベント帰属を実施。

### 3.7 東京23区 公式固定資産税路線価
東京都主税局の「令和6基準年度 固定資産税路線価図データ」（CC BY 4.0）をベクタータイル化した `public/tiles/tokyo_official.pmtiles`（`z9〜z14`、285タイル、315,871地物、14.93 MiB）を同梱しています（※変換済みアーカイブをリポジトリに同梱しており、原本からの変換スクリプトは未収録です）。

---

## 4. 空間補間アルゴリズム（点データ → 道路ラインへの推定）

### 4.1 2026年推定地価（対数空間での逆距離加重法：Log-IDW）
1. 林地除外後の全 46,606 地点を `0.025度` 空間ビンへ索引化。
2. 道路の幾何学的延長中点から緯度補正付き厳密ビン範囲で `3.0km` 圏内を走査し、最寄り地点が `1.6km` 以内であれば近い順に最大 `K=8` 地点を取得。
3. 対数価格 $\ln(p)$ に対して逆距離加重平均（加重幾何平均）を算出：
   $$w_i = \frac{1}{d_i^2 + 0.015}, \qquad \hat{p}_{2026} = \exp\left(\frac{\sum w_i \ln p_i}{\sum w_i}\right)$$
   10千円/㎡未満の低価格帯は小数（2千円未満は小数2桁、10千円未満は小数1桁）を保持し、都市部（10千円以上）は整数丸めとすることで、タイル容量増を抑えつつ低価格帯の騰落率精度を確保しています。前年比 `r` は有効な前年比を持つ近傍点のみで加重平均し、該当がなければ属性を省略します。

### 4.2 過去9時点の推定（同一地点推移比補間）
年代をさかのぼるほど地点数が減るコンポジション・バイアスを防ぐため、`0.05度` 履歴ビンから緯度補正付き厳密範囲で `6.0km` 圏内の最大 `K=8` 地点を取得し、同一地点の対数変化比 $\ln(p_{i,Y}/p_{i,2026})$ を加重平均したうえで、**丸め前の現在推定地価** $\hat{p}_{2026}$ に掛け戻して過去9時点（`p91`〜`p23`）を算出します（`0.002度` グリッドキャッシュ使用）。

### 4.3 エリア騰落差の道路補間（`enrich_roads_outperformers.py`）
43,660 地点の市区町村平均比（全用途／同用途×4起点年）を、近距離 `2.5km` 以内の最大6地点（近距離に有効候補がない場合のみ `4.5km` 以内の最大6地点）で IDW 補間し、全道路チャンクへ付与します（※自治体境界付近では隣接自治体の基準が混合する推定値であり、地点ごとの厳密な実測順位は「実測スポット」で確認できます）。

---

## 5. ベクトルタイル生成・検証・GitHub Pages 分割設計

- **段階的間引き（`build_pmtiles.mjs`）**：道路種別クラス（`c=0..2`）に応じ、`z8〜z9` は主要幹線のみ、`z10` は補助幹線まで、`z11〜z13` は全路線を収録し、出力前に一時属性 `c` を削除。
- **検証付きアトミック梱包**：
  - `pack_pmtiles.py` / `pack_zoning_pmtiles.py` / `pack_pop500m_pmtiles.py` / `pack_railways_pmtiles.py` / `pack_outperformers_pmtiles.py` は事前ズーム検査・`tile_manifest.json` 照合（500m人口・鉄道は全タイルの gzip 展開＋MVT レイヤー名実解析）・TileJSON 3.0 `fields` 出力・100MB 制限検査のうえ一時ファイルから `os.replace()` で置換。
- **地域別7分割とロールバック保護（`split_for_github.py`）**：
  - `z8` 親タイル単位でグルーピングし、オーバーズーム重複ゼロのまま **7分割（`japan_roads_0..6.pmtiles`）** へ分割。各ファイルの `bounds` を PMTiles ヘッダ・`public/tiles/roads_manifest.json`・`public/index.html` の `ROAD_PART_BOUNDS` へ自動同期します。
  - 単一ファイル 75 MiB 超過時は警告・100 MB 超過時および `public/` 全体 1 GB 超過時は置換を拒否し、置換中はバックアップ退避＋ロールバック復元（復元失敗時はバックアップを保持して次回起動を停止）を行います。

| ファイル | ズーム範囲 | タイル数 | 容量（MiB） |
|---|---:|---:|---:|
| `japan_roads_0..6.pmtiles`（7分割） | z8〜z13 | 21,253 | 計 407.89（各 32.61〜77.54） |
| `japan_points.pmtiles`（46,606地点） | z6〜z13 | 14,740 | 47.36 |
| `japan_outperformers.pmtiles`（43,660地点） | z5〜z11 | 2,447 | 38.34 |
| `japan_pop500m.pmtiles`（3階層：10km/2km/500m・528,991セル） | z5〜z11 | 3,119 | 59.56 |
| `japan_zoning.pmtiles`（105,795ポリゴン） | z8〜z13 | 10,197 | 38.20 |
| `tokyo_official.pmtiles`（315,871地物） | z9〜z14 | 285 | 14.93 |
| `japan_railways.pmtiles`（3層：路線/廃線/駅） | z5〜z13 | 11,742 | 6.78 |
| **PMTiles 合計（13ファイル）** | — | **63,783** | **613.06**（`public/` 全体 613.33 MiB） |

---

## 6. ブラウザでの描写とインタラクション

### 6.1 レイヤー重ね順（下→上）と遅延読み込み
初期起動時は淡色背景地図・全国道路7分割（各 `bounds` 付き）・東京23区公式路線価のみを登録し、その他のレイヤー（広域俯瞰・実測ピン・500mメッシュ人口・用途地域・ハザード7種・鉄道3層・エリア騰落差・他3種背景地図）は初回必要時に動的追加します。

1. **背景地図**（`base-pale`、遅延追加：`base-std` / `base-blank` / `base-photo`）
2. **500mメッシュ人口（1995〜2050年）**（遅延追加：`pop-macro-fill`［z5〜7］／`pop-coarse-fill`［z7〜9］／`pop-500-fill`［z9〜］／`pop-500-outline`［z12〜］）
3. **都市計画 用途地域**（遅延追加：`zoning-fill` / `zoning-outline`、都市計画図の配色を参考にした13色）
4. **ハザードマップ（道路の下を選択時）**（遅延追加：`hazard-flood` / `naisui` / `hightide` / `tsunami` / `kyukeisha` / `dosekiryu` / `jisuberi`）
5. **広域カラー俯瞰**（遅延追加：`japan-overview`［z6〜8.8］／`outperformers-overview`［z5〜8.8］）
6. **全国道路ライン**（`japan-line-0`〜`japan-line-6`：通常地価・騰落率・エリア騰落差グラデーション・モノクロ背景を GPU 式で切替）
7. **東京23区公式路線価**（`tokyo-line`：2026年・通常地価モード時のみ表示）
8. **ハザードマップ（道路の上を選択時）**
9. **時系列鉄道（遅延追加）**：`railways-abandoned-casing` → `railways-abandoned`（`ab <= yr < re`）→ `railways-casing` → `railways-line`（種別カラー／モノクロ）→ `railways-stations`
10. **エリア騰落差 実測スポット**（遅延追加：`outperformers-glow` → `outperformers-core`）
11. **全国実測地点ピン**（遅延追加：`japan-points`）

### 6.2 GPU 式（Style Expressions）・クリック優先度・UI安全性
- **GPU 式による動的切替**：年代タイムスライダー（10時点）、長期騰落率5種（`safeDenom = ['case', ['>', bExpr, 0], bExpr, 1]` により 1千円/㎡未満の低価格帯も正確に計算）、エリア騰落差グラデーション、下限フィルタをタイル再取得なしで切り替えます。
- **クリック優先順位**（ホバー HUD バーは廃止済み、不透明度0%の道路はクリック候補から除外）：
  - 通常時：`実測ピン → 騰落差スポット → 鉄道駅 → 鉄道路線 → 廃線跡 → 東京23区公式 → 全国道路 → 広域俯瞰 → 用途地域 → 500mメッシュ人口`
  - エリア騰落差「実測スポット」モード時は `騰落差スポット` を `実測ピン` より優先。
  - 東京23区公式路線価クリック時は、下限フィルタOFFかつ直下ヒット時は O(1) で、フィルタ有効時や広域ズーム時は `querySourceFeatures`＋線分単位 bbox 事前棄却により、価格下限フィルタに左右されず最寄り道路の過去推移を取得します。
- **セキュリティ・A11y・レスポンシブ**：
  - 全ポップアップ属性に `escapeHtml()` および有限数チェックを統一適用。
  - インライン SVG グラフは年次欠損を破線で区別し、比較基準年マーカー・キーボード（`←`/`→`/`Home`/`End`）・単一ポインタID追跡タッチ読み取りに対応。
  - PC（`> 768px`：中間幅 `769〜1260px`・短画面横向き `<= 500px` 対応・凡例スクロール）・スマホ（`<= 768px`：ボトムシート・ドロワー凡例・sticky 閉じるボタン・`inert`/フォーカス復元）・常設「出典・利用条件」ダイアログを統合実装。

---

## 7. データ再構築コマンド一覧（再現手順）

### 前提環境
- **Python 3**（`osmium`, `pmtiles` パッケージ導入済み）
- **Node.js 18+**（`geojson-vt`, `vt-pbf` 導入済み）
- 環境変数 `DATA_ROOT`（未設定時は既定のローカルデータディレクトリを使用）
- ※ `public/tiles/tokyo_official.pmtiles` は変換済み同梱アーカイブのため下記コマンドでは再生成しません。

```bash
# 1. 国土数値情報（L01-26 / L02-26）と日本 OSM PBF のダウンロード＆検証
python scripts/download_japan_data.py

# 2. 全国実測地点（46,606地点・林地除外・44年時系列）とエリア騰落差（43,660地点）を生成
python scripts/build_japan_points.py
python scripts/build_japan_outperformers.py

# 3. OSM 全国道路抽出＋2026年/過去9時点補間 → エリア騰落差の道路付与（※必ず MVT 生成前に実行）
python scripts/extract_japan_roads.py
python scripts/enrich_roads_outperformers.py

# 4. 実測地点・全国道路の MVT 生成 → 梱包 → 地域別7分割（roads_manifest.json & index.html 自動同期）
node --max-old-space-size=8192 scripts/build_pmtiles.mjs
python scripts/pack_pmtiles.py
python scripts/split_for_github.py

# 5. エリア騰落差（実測スポット／広域俯瞰）の MVT 生成＆梱包
node --max-old-space-size=4096 scripts/build_outperformers_pmtiles.mjs
python scripts/pack_outperformers_pmtiles.py

# 6. 都市計画 用途地域（A55-24 全国47都道府県）の抽出 → MVT 生成 → 検証付き梱包
python scripts/build_japan_zoning.py
node --max-old-space-size=4096 scripts/build_zoning_pmtiles.mjs
python scripts/pack_zoning_pmtiles.py

# 7. 全国 500mメッシュ人口（1995〜2050年・e-Stat＋国交省R6推計）の統合 → 3階層MVT生成 → MVT層別検証付き梱包
python scripts/build_japan_pop500m.py
node --max-old-space-size=6144 scripts/build_pop500m_pmtiles.mjs
python scripts/pack_pop500m_pmtiles.py

# 8. 時系列鉄道・廃線跡・駅（N05-25 1991〜2025年末）の抽出 → MVT 生成 → MVT層別検証付き梱包
python scripts/build_japan_railways.py
node --max-old-space-size=4096 scripts/build_railways_pmtiles.mjs
python scripts/pack_railways_pmtiles.py

# 9. ローカル起動＆動作確認（http://127.0.0.1:8765）
node server.mjs
```
