# 技術解説・データ収集と描写の仕組み（ARCHITECTURE）

本ドキュメントでは、「日本全国 地価・路線価マップ（1983〜2026年 変遷対応）」において、**どのような技術を採用し、どのようにデータを収集・加工し、ブラウザ上で高速に描写しているか**を解説します。

---

## 1. システム全体像

バックエンドの地図タイルサーバやデータベースを一切持たず、**事前に生成したベクトルタイル（PMTiles）を GitHub Pages に静的配置し、ブラウザが HTTP Range リクエストで必要部分だけを読み込んで WebGL 描写する**「完全サーバレス構成」を採用しています。

```mermaid
flowchart TD
    subgraph Sources["1. オープンデータ収集"]
        MLIT["国土交通省 国土数値情報<br/>L01-26 地価公示 / L02-26 地価調査<br/>（全国 47,021地点・1983〜2026年）"]
        OSM["OpenStreetMap (Geofabrik)<br/>japan-latest.osm.pbf<br/>（全国道路ネットワーク）"]
        TOKYO["東京都主税局<br/>令和6基準年度 固定資産税路線価<br/>（東京23区公式データ）"]
    end

    subgraph Pipeline["2. 前処理・空間補間・タイル生成（Python / Node.js）"]
        PTS["build_japan_points.py<br/>44年時系列抽出＆GeoJSON化"]
        ROADS["extract_japan_roads.py<br/>455万路線抽出＋対数IDW補間＋過去推移比補間<br/>（z8 地理チャンク 77分割）"]
        MVT["build_pmtiles.mjs<br/>geojson-vt → vt-pbf → gzip<br/>（MVTベクトルタイル生成）"]
        PACK["pack_pmtiles.py & split_for_github.py<br/>PMTiles化＆地域別5分割（各75MB未満・bounds自動同期）"]
    end

    subgraph Hosting["3. 配信（静的ホスティング）"]
        GHP["GitHub Pages / server.mjs<br/>index.html + PMTiles群（計 約423MB）"]
        GSI["国土地理院<br/>背景タイル & 住所検索API"]
    end

    subgraph Browser["4. クライアント描写（MapLibre GL JS）"]
        PM["pmtiles.js<br/>HTTP Range 部分取得"]
        GL["MapLibre GL JS (WebGL)<br/>GPU Style Expressions による<br/>年代・騰落率・フィルタ即時切替"]
        SVG["インラインSVGチャート<br/>最大44年の価格推移グラフ"]
    end

    MLIT --> PTS
    PTS --> MVT
    PTS --> ROADS
    OSM --> ROADS
    ROADS --> MVT
    MVT --> PACK
    PACK --> GHP
    TOKYO --> GHP
    GHP --> PM
    PM --> GL
    GSI --> GL
    GL --> SVG
```

---

## 2. 使用技術スタック

| 分類 | 技術・ライブラリ | 主な役割と選定理由 |
|---|---|---|
| **地図描写** | **MapLibre GL JS** (`v4.7.1`) | WebGL ベースのオープンソース地図エンジン。全国455万路線規模のベクターデータを60fpsで滑らかに描画でき、GPU側で色分け・騰落率計算・フィルタを即座に切り替えられるため採用。 |
| **タイル配信形式** | **PMTiles** (`v3.2.1`) ＋ **MVT** (Mapbox Vector Tiles, gzip) | 数万個のタイルファイルを1つのアーカイブに格納し、HTTP `Range` リクエストだけで表示範囲のタイルだけを取得できる形式。タイルサーバ不要で GitHub Pages 上でそのまま運用可能。 |
| **フロントエンド** | **Vanilla HTML / CSS / JavaScript**（単一ファイル [`public/index.html`](public/index.html)）＋ **インラインSVG** | フレームワークやバンドラを排し、保守性と読み込み速度を優先。ポップアップ内の推移グラフも外部チャートライブラリを使わず軽量SVGで直接描画。 |
| **データ収集・補間** | **Python 3** ＋ `osmium` ＋ `pmtiles` | 巨大な OSM PBF（約2GB）の高速ストリーミング解析に `pyosmium`、PMTiles の生成・分割に公式 `pmtiles` パッケージを使用。 |
| **ベクトルタイル化** | **Node.js** ＋ `geojson-vt` ＋ `vt-pbf` ＋ `zlib` | GeoJSON を高速にズームレベル別の MVT バイナリ（Protocol Buffers）へ変換・gzip 圧縮するため採用。 |
| **背景地図・ハザード・検索** | **国土地理院タイル** / **国土交通省 ハザードマップポータルサイト** / **住所検索API** | 淡色・標準・白地図・航空写真の4種背景タイル、公式ハザードマップ（洪水・内水・高潮・津波・土砂災害）のXYZラスタタイル、駅名・地名ジオコーディングに利用。 |
| **ホスティング / CI** | **GitHub Pages** ＋ **GitHub Actions**（[`.github/workflows/pages.yml`](.github/workflows/pages.yml)） | `main` ブランチへのプッシュをトリガーに `public/` を自動デプロイ。ローカル検証用に HTTP Range 対応の簡易サーバ（[`server.mjs`](server.mjs)）も同梱。 |

---

## 3. データの収集方法と構造

### 3.1 全国地価データ（47,021地点・最大44年分）
[`scripts/download_japan_data.py`](scripts/download_japan_data.py) で、国土交通省「国土数値情報」から全国版の2種類の公式データを自動取得しています。

1. **地価公示（`L01-26`）**：25,565地点（毎年1月1日時点）
2. **都道府県地価調査（`L02-26`）**：21,456地点（毎年7月1日時点）

両データの GeoJSON には、最新年（2026年）の価格や前年比だけでなく、**1983年（昭和58年）〜2026年（令和8年）までの44年分の年次価格属性**（`L01_062`〜`L01_105`、`L02_056`〜`L02_099`）が標準で収録されています。

[`scripts/build_japan_points.py`](scripts/build_japan_points.py) では、各地点から以下を抽出しています：
- 基本属性：最新地価 `p`（千円/㎡）、前年比 `r`（%）、種別 `t`（地価公示／地価調査）、用途 `u`（住宅／商業／工業／その他）、住所 `a`、最寄駅 `s`、駅距離 `d`、用途地域 `z`
- **44年フル時系列（グラフ用）**：開始年 `hy` とカンマ区切り価格列 `h`（例：`"hy": 1991, "h": "155,170,200,...,164"`）。小数点 `.0` を省き欠損年は空文字とすることで、47,021地点の44年分をコンパクトに保持。
- **9時点マイルストーン数値（GPU即時描画用）**：`p91`（1991）, `p96`（1996）, `p01`（2001）, `p06`（2006）, `p11`（2011）, `p16`（2016）, `p20`（2020）, `p21`（2021）, `p23`（2023）

### 3.2 全国道路ネットワーク（4,557,699路線）
Geofabrik が公開する日本全体の OpenStreetMap データ（`japan-latest.osm.pbf`）を取得し、[`scripts/extract_japan_roads.py`](scripts/extract_japan_roads.py) で `osmium.SimpleHandler` によりストリーミング走査しています。
- 対象 `highway` タグ：`trunk`, `primary`, `secondary`, `tertiary`, `unclassified`, `residential`, `living_street`（高速道路や歩道・林道などを除外し、市街地・生活道路を中心に抽出）
- 地価実測地点から一定距離内（1.6km以内）にある **4,557,699本** の道路ラインを保持。

### 3.3 東京23区 公式固定資産税路線価
東京都主税局が CC BY 4.0 で公開している「東京都23区 令和6基準年度 固定資産税路線価図データ」をベクタータイル化し、`public/tiles/tokyo_official.pmtiles`（z9〜z14、285タイル、14.9 MB）として格納しています。

---

## 4. 空間補間アルゴリズム（点データ → 道路ラインへの価格推定）

全国47,021地点の「点（実測地価）」から、455万本の「線（道路ライン）」へ地価と過去変遷を推定する処理が本プロジェクトの中核です（[`scripts/extract_japan_roads.py`](scripts/extract_japan_roads.py)）。

### 4.1 2026年推定地価の算出（対数空間での逆距離加重法：Log-IDW）
1. 全47,021地点を `0.025度`（約2.5km）四方の空間ビンに索引化。
2. 各道路の中点座標から周囲 3×3 ビンを検索し、最も近い実測地点が `1.6km` 以内であれば、近い順に最大 `K=8` 地点を取得。
3. 地価は桁が大きく異なる（地方の数千円〜銀座の数千万円）ため、**通常の算術平均ではなく対数価格 $\ln(p)$ に対して逆距離加重平均（＝加重幾何平均）** を計算します：
   $$w_i = \frac{1}{d_i^2 + 0.015}, \qquad \hat{p}_{2026} = \exp\left(\frac{\sum w_i \ln p_i}{\sum w_i}\right)$$
   これにより、近傍に1点だけ突出した商業地があっても住宅街の推定値が極端に引きずられにくくなります。

### 4.2 過去9時点の推定（「同一地点の推移比」補間によるバイアス除去）
年代をさかのぼるほど実測地点数は減少します（2026年は47,021地点、1991年は13,674地点）。もし各年を独立して補間すると、「1991年には無かった駅前の高額商業地点が2026年には存在する」といった**地点構成の変化（コンポジション・バイアス）**により、見かけの急騰・急落が発生してしまいます。

これを防ぐため、過去年の道路価格 $\hat{p}_Y$ は以下の **同一地点比率補間** で算出しています：
1. `0.05度`（約5km）の履歴用空間ビンを作成し、各地点で「2026年と対象年 $Y$ の両方に実測値が存在する年」について対数比 $r_{i,Y} = \ln(p_{i,Y} / p_{i,2026})$ を事前計算。
2. 道路の近傍（最大 `6.0km` 圏内）から、対象年 $Y$ の比率を持つ近い順に最大 `K=8` 地点を取得し、逆距離加重平均（$w_i = 1 / (d_i^2 + 0.025)$）で地域の変化倍率を算出。
3. 2026年の推定価格に掛け戻して過去価格を決定：
   $$\hat{p}_Y = \max\left(1, \text{round}\left(\hat{p}_{2026} \cdot \exp\left(\frac{\sum w_i \ln(p_{i,Y}/p_{i,2026})}{\sum w_i}\right)\right)\right)$$
4. さらに、変化比率は絶対価格より空間的に滑らかであるため、`0.002度`（約180m）のグリッドキャッシュを導入。これにより455万路線×9時点の補間を純粋な Python のみで **約100秒** で完了させています。

---

## 5. ベクトルタイル生成と GitHub Pages 向け分割設計

### 5.1 z8 地理チャンクによる省メモリタイル生成
全国455万路線を一括でメモリに載せると数GB以上のRAMを消費するため、以下のパイプラインで分割処理しています。
1. **チャンク書き出し**：抽出時に道路をズーム8（`z8`）のタイル範囲ごとに NDJSON ファイル（全国77チャンク）へ分割保存。
2. **MVT 変換**（[`scripts/build_pmtiles.mjs`](scripts/build_pmtiles.mjs)）：1チャンクずつ `geojson-vt` に読み込み、その `z8` 領域配下の `z8〜z13` タイル（計 21,773 タイル）を生成して `vt-pbf` ＋ `gzip` 化。広域ズームの描画負荷とデータ容量を抑えるため、道路種別クラス（`trunk/primary/secondary`・`tertiary`・生活道路）に応じて **`z8〜z9` は主要幹線のみ、`z10` は補助幹線まで、`z11〜z13` は全路線** を収録する段階的間引きを行い、一時的な種別属性は MVT 出力時に除去しています。
   - 全国実測ピンも同様に `z6〜z13`（15,103タイル）を生成。
3. **PMTiles 梱包**（[`scripts/pack_pmtiles.py`](scripts/pack_pmtiles.py)）：Hilbert 曲線順の TileID（`zxy_to_tileid`）でソートして単一アーカイブへ書き込み。

### 5.2 GitHub 100MB 制限への対応（オーバーズーム重複ゼロ＋地域別 `bounds` 設定）
全道路アーカイブは合計約322MBになり、GitHub の1ファイル上限（100MB）を超えます。そこで [`scripts/split_for_github.py`](scripts/split_for_github.py) で次の工夫を行っています。
- すべてのタイル（`z8〜z13`）を **z8 の親タイル座標 `(x >> (z-8), y >> (z-8))` でグルーピング**。
- 西から東へ並べて 1ファイル 75MB 未満になるように **5ファイル（`japan_roads_0.pmtiles` 〜 `japan_roads_4.pmtiles`）** に分割。
- 各ファイルが独立した完全な `z8〜z13` ピラミッドを持つため、高ズーム（`z14〜z18`）でのオーバーズーム時にもファイル間で道路が二重描画されません。
- さらに各分割ファイルの z8 ブロック群から正確な地理的 `bounds`（最小／最大緯度経度）を算出して PMTiles ヘッダ・`public/tiles/roads_manifest.json` へ書き出すとともに、`public/index.html` 内の `ROAD_PART_BOUNDS` マーカー領域を自動同期することで、表示範囲外の地域アーカイブを読み込まない構成とフロントエンドとの整合性を保証しています。

| ファイル | ズーム範囲 | タイル数 | 容量 |
|---|---:|---:|---:|
| `japan_points.pmtiles` | z6〜z13 | 15,103 | 47.3 MB |
| `japan_roads_0..4.pmtiles`（5分割） | z8〜z13 | 21,773 | 計 322.3 MB（各 34.5〜74.1 MB） |
| `japan_zoning.pmtiles`（全国用途地域13種） | z8〜z13 | 10,197 | 38.2 MB |
| `tokyo_official.pmtiles` | z9〜z14 | 285 | 14.9 MB |

---

## 6. ブラウザでの描写とインタラクションの仕組み

[`public/index.html`](public/index.html) におけるクライアント側レンダリングの設計ポイントです。

### 6.1 レイヤー構成と遅延読み込み（Lazy Load）
初期起動時は **淡色背景地図・全国道路（5分割、地域別 `bounds` 付き）・東京23区公式路線価（23区 `bounds` 付き）** のみを登録し、初期OFFのレイヤー（実測ピン・用途地域・ハザード7種・切替用背景地図）はユーザーが初めてONにした瞬間に `addSource` / `addLayer` で動的に追加します。Zオーダー（下→上）は補助関数により常に以下の順序で保たれます。
1. **背景ラスターレイヤー**（`base-pale`、遅延追加：`base-std` / `base-blank` / `base-photo`）：国土地理院タイル。
2. **全国 都市計画「用途地域」ベクターレイヤー**（遅延追加：`zoning-fill` / `zoning-outline`）：国土数値情報 `A55-24`（全国47都道府県・1,214自治体・106,002ポリゴン）から生成した `japan_zoning.pmtiles`（38.2 MB）を法定13色（住居系・商業系・工業系）で塗り分け＋境界線描画。種別フィルタ・塗りの濃さ・路線価モノクロ化連携に対応し、クリックで用途地域名・建ぺい率・容積率・解説を表示。
3. **ハザードマップラスターレイヤー**（遅延追加：`hazard-flood` / `hazard-naisui` / `hazard-hightide` / `hazard-tsunami` / `hazard-kyukeisha` / `hazard-dosekiryu` / `hazard-jisuberi`）：国土交通省 `disaportaldata.gsi.go.jp` の全国統合公式 XYZ タイル（z2〜z17）。地価（暖色〜紫）との色被りを防ぐため、GPU 側での色分離モード（**ハザード暗影**＝`raster-saturation / contrast / brightness-max` によるダーク影化、**地価モノクロ**＝道路ラインを紺黒モノクロ17階調へ切替、**両方カラー**）および「道路の下／道路の上」の重ね順切替（`map.moveLayer`）に対応。
4. **全国道路ベクターレイヤー**（`japan-line-0` 〜 `japan-line-4`）：5分割の PMTiles をそれぞれ地域別 `bounds` 付きソースとして登録し、同一の `paint` / `filter` 式を一括適用。GPU 頂点数を抑えるため `line-cap: 'butt'` / `line-join: 'miter'` を採用。
5. **東京23区公式路線価レイヤー**（`tokyo-line`）：2026年・地価表示時のみ全国道路の上に重ねて優先表示。過去年や騰落率モード時は自動で `visibility: 'none'` に切り替え、全国統一基準で比較できるように制御。
6. **全国実測地点サークルレイヤー**（遅延追加：`japan-points`）：デフォルトOFF、トグルONで47,021地点の円マーカーを最前面に描画。

### 6.2 GPU 式（Style Expressions）による 0ms 動的切替
年代タイムスライダーや騰落率モードの切替では、**タイルの再ダウンロードや JavaScript でのループ再計算を一切行わず**、MapLibre GL の `setPaintProperty('line-color', expr)` で GPU シェーダ式を差し替えています。

- **年代タイムスライダー（`buildPriceExpr`）**：
  選択中の年代に対応するプロパティ（`p91`〜`p23`, `p`）を `['to-number', ['get', prop], 0]` で参照し、17色の `step` 式で色分け。観測データが存在しない年代のピンは `case` 式で薄いグレーにフォールバック。
- **長期騰落率マップ（`buildRateExpr`）**：
  5年比・10年比・コロナ前比・バブル期比の値はタイルに重複保存せず、**GPU 式内でリアルタイムに変化率を計算**しています：
  ```js
  const pExpr = ['to-number', ['get', 'p'], 0];
  const bExpr = ['to-number', ['get', baseProp], 0];
  const pctExpr = ['*', ['/', ['-', pExpr, bExpr], ['max', 1, bExpr]], 100];
  ```
  これにより、タイル容量を増やさずに5種類の騰落率ヒートマップと期間別カラースケールを実現しています。
- **下限フィルタ（`applyFilter`）**：
  表示中の年代プロパティに対して `map.setFilter(id, ['>=', ['to-number', ['get', prop], 0], minVal])` を適用。

### 6.3 ホバーHUD・クリックポップアップとSVG推移グラフ
- **空間ヒット判定の最適化（`queryRenderedFeatures`）**：
  - `mousemove` は `requestAnimationFrame`（最小間隔 32ms）で間引き、地図の移動・ズーム中（`movestart`〜`moveend`）はスキップ。タッチ端末ではホバー監視自体を無効化。
  - 現在ロード済みかつ表示中（visible）のレイヤーだけを1回の `queryRenderedFeatures` で一括取得し、**「実測ピン → 東京公式路線価 → 全国道路 → 用途地域」** の優先順で判定しています。
  - 東京23区公式路線価をクリックした場合も、同じ座標の背面にある全国道路フィーチャを同時に取得し、「公式固定資産税路線価」と「周辺の1991〜2026年推定推移グラフ」を1つのポップアップに合成して表示しています。
- **インラインSVG推移グラフ（`mountHistoryChart`）**：
  - 実測ピンは `hy` と `h` をパースして最大44年分（1983〜2026年）、道路は `p91`〜`p` の10時点を折れ線＋エリアグラデーションとして描画。
  - 最高値ドット、タイムスライダー選択年の縦点線マーカー、透明なヒット領域 `<rect>` によるマウス追従クロスヘア（最寄り年の価格・坪単価をリアルタイム表示）、`全期間`／`直近10年` タブ切替を外部ライブラリなしで実装しています。

---

## 7. データ再構築コマンド一覧（再現手順）

生データ取得から GitHub Pages 用 PMTiles 分割まで、以下の順に実行することで全データを再現できます。

```bash
# 1. 国土数値情報（L01/L02）と日本OSM PBFのダウンロード
python scripts/download_japan_data.py

# 2. 全国47,021地点の44年時系列GeoJSONと補間用インデックスを生成
python scripts/build_japan_points.py

# 3. OSM道路抽出＋2026年＆過去9時点の空間補間（既存チャンク再計算時は --enrich-only）
python scripts/extract_japan_roads.py

# 4. MVTベクトルタイル生成（z6..13 地点 / z8..13 道路）
node --max-old-space-size=4096 scripts/build_pmtiles.mjs

# 5. PMTilesアーカイブ化＆GitHub 100MB制限向けの地域別分割
python scripts/pack_pmtiles.py
python scripts/split_for_github.py

# 6. ローカル起動（http://127.0.0.1:8765）
node server.mjs
```
