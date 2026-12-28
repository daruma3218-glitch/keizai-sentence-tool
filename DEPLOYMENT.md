# 本番更新

スタッフ用URLは `https://sozai.apprendre.jp/materials`（素材スタジオ）。Renderの表示・通知名は `sozai-studio`（2026-10-14変更・旧 `sentence-studio`）。サーバーの契約アカウント名に依存しない入口を使用する。

- 対象サービスIDは `srv-daq9ags9v7es73catk50`。名称変更でサービスを新設・停止していない。
- `sentence.apprendre.jp` とonrender.comの旧画面は新URLへ転送する（2026-10-19）。旧パスワードの送信・旧セッションだけのAPI利用は401。すべての制作画面・APIでCloudflareの署名・発行元・宛先・期限を毎回検証する。
- 画像担当向け教材の共有先は `https://keizai-sentence-tool-kouta.onrender.com/howto`。`material_tutorial.FILES` に列挙した固定ページ・表示部品・動画・PDF・練習版の GET/HEAD のみログイン不要。URLを転送された人も見られるため、架空の例と公開を確認した素材だけを置く。制作画面・会員情報・APIとは接続しない。操作の変更時は動画の時刻、PDFのページ、練習の開始位置、共有済みの `#append` などのリンクを合わせて確認する。
- 機械の稼働版確認は `https://keizai-sentence-tool-kouta.onrender.com/version`。新しい人向けURLはCloudflare Accessの認証があるため、匿名の監視には使わない。
- Renderの既定ホスト自体は無効化しない。GET/HEADの`/version`と署名必須の更新制御`/_ops/deploy/drain`を維持する。本番判定はRender標準の`RENDER_SERVICE_ID`で、AUD設定漏れも拒否する。
- リポジトリ名、Renderの内部ホスト名・`RENDER_SERVICE_NAME`、`/version` の `service`、書き出しの `source_tool=sentence` は既存連携の識別子として保持する。現在の画面名・通知名とは区別する。

本番の通常ブランチは `main`。Render の Auto-Deploy は **Off**（2026-09-28 10:45 に切り替え・社長承認）。main への push は、
本番の見張り（`deploy_guard.check_upstream`）が生成の合間に Deploy Hook で配置する（下の「新しいコミットの配置」）。
GitHub Actions で認証・保存済み結果のダウンロード・再開・更新ガードを検査し、
Render のビルドでも同じテストを実行する。API生成やCLI呼び出しは行わない。

## Render 設定

- Build: `pip install -r requirements.txt pytest==8.4.2 && python scripts/check_production.py`
- Pre-deploy: `python deploy_guard.py`
- Start: `gunicorn 'migration_entry:create_app()' --bind 0.0.0.0:$PORT --timeout 600 --workers 1 --threads 8 --worker-tmp-dir /dev/shm`
- Python: 3.14.3（GitHub の自動の確認も 3.14 で動かす。確認用の枝へ push すると、本番に触れずに同じ試験を回せる）、Starter、既存の10GBディスク `/data`、`DATA_DIR=/data`
- `MIGRATION_ACCESS=active`、既存の `APP_PASSWORD` / `SECRET_KEY` / API設定を保持する。
- `RENDER_DEPLOY_HOOK`: このサービス自身の既存 Deploy Hook URL を Render の非公開環境変数に保存する。
  GitHub やPCには保存しない。**ref パラメータを付けない**。特定コミット用Hookは自動配置を無効にするため。
- `RENDER_EXTERNAL_URL` / `RENDER_GIT_COMMIT` / `RENDER_INSTANCE_ID` はRenderの標準環境変数を使う。
- 同時配置ポリシーは `Wait`。新規Blueprintをこの設定の代わりに適用しない。
- Auto-Deploy: **Off**。`RENDER_GIT_REPO_SLUG` / `RENDER_GIT_BRANCH`（Renderの標準環境変数）で見張る先が決まる。

## 一覧の負荷と死活確認（2026-12-22）

- Render の確認先は既存の `/version`。実際の監視と同じ `User-Agent: Render/1.0` で、アプリが応答し保存先を参照できれば `ready: true` と稼働版を返す。保存先を参照できない場合は 503。通常の `/version` で別途、生成ワーカー、受付、永続化、従量切替の状態も照合する。保管の証明を受け取る処理は本番ワーカーで独立に動く。
- 一覧の縮小画像は画面付近から同時2件まで。認証・案件・候補・保存ファイルを確認し、前と同じ縮小版なら再変換せず 304 を返す。変換の待機と処理には全体で最大4スレッドを使う。超過時は 429 を返し、画面は縮小画像の取得だけを間隔を広げながら最大3回やり直す。生成や保存の再送はしない。
- 遅延時は Render の Events と Logs で再起動前後の `?view=card`、`/version`、保存の応答を照合し、Metrics の 502 とメモリも確かめる。復旧記録の時刻差だけで利用者への影響時間を判断しない。

## メモリ（2026-12-25）

- 起動の最初に `image_memory.keep_memory_returnable()` が、使い終わった大きなメモリをその場で OS へ返す設定にする
  （glibc の `mallopt`。Render の環境変数は変えない）。起動の記録に `[memory] return finished memory at once: True` が出る。
- 理由：絵や大きな一覧を扱うたびに、使い終わった分がスレッドごとの置き場に残り、スタッフが使う日は512MBの97%まで
  増えていた（12/24）。置き場の端に残った分は `malloc_trim` でも返らない。
- 本番と同じ起動・同じ版・512MBの器での負荷試験（265場面の回・1章15枚・手直し・書き出し・4人が同時、を5回くり返す）：
  直す前は約390MB、直した後は約200MBで横ばい。Python 3.14.3 と 3.14.11 の差は無かった。
- Metrics の Memory が8割を超えて戻らない時は、まず上の記録が `True` かを見る。

### メモリ超過の切り分け（2026-12-28）

- Render の Events で停止理由と時刻を確認し、同じインスタンスの Logs で `[memory-watch]` を検索する。計測はワーカー内で起動し、既存の標準出力だけを使う。専用の外部送信・データ保存・公開APIはない。計測できない場合は `unavailable` を出して通常の処理を続ける。
- `ready` にメモリ上限とZIPの一時保存先の種類（`temp_fs`）が出る。主な操作は `begin` と `end` を同じ起動内の `seq` で照合する。書き出しは `materials.export`、控えは `vault.snapshot`、送信は `zip.send`。送信の `size_mib` は応答予定量で、端末での保存完了は示さない。通信中断時も一時ZIPは応答を閉じた時に片付ける。
- `rss` は処理プロセスの常駐量、`hwm` は起動後の最高値、`group` は同じ制限を共有する全体の使用量。Linuxで読める範囲で `anon`（匿名メモリ）、`file`（ファイルのキャッシュ等）、`shmem`（共有メモリ、tmpfs等）、`inactive_file` も記録する。内訳は重なるため合算しない。単位はMiB、時間はミリ秒。
- `sample` は使用量や最高値が前の基準から32 MiB以上増えた時と約5分ごと。`pressure` は常駐量と全体から inactive_file を引いた値の大きい方が上限の8割以上になった時の目安。Renderの停止判定とは別。操作中は約0.1秒ごと、待機時は約1秒ごとに調べる。短い画像取得や定期確認は通常は個別に出さず、上昇時の `active` に処理名と並行数を残す。通常の死活確認は計測対象外。
- 強制終了では終了行が残らないことがある。直前の開始行、`active`、`peak_rss` と `peak_group`、HTTPエラー、再起動後の再開記録を照合する。測定値は処理中に観測した全体量で、1操作だけの消費量とは限らない。短い上昇は見逃すことがある。ログに案件名・ID・本文・URL・画像を追加しない。

## 新しいコミットの配置（2026-09-28〜）

push のたびに Render が配置を始めると、生成中は下の Pre-deploy が「保留」で終わり、Render はそれを
**Deploy failed** と数えてメールを送っていた（9/27 に6件。中身は保留で実害なし）。そこで Auto-Deploy を切り、
本番のサーバー自身が次のように配置する。

1. 1分ごとに GitHub の公開リポジトリの `main` の最新コミットを読む（`info/refs`。鍵なし・REST APIの回数制限を使わない）。
2. 動いている版（`RENDER_GIT_COMMIT`）と違うコミットを見つけたら、**2分**待つ（続けて push されたら最後の1回だけ配置）。
3. 生成中・順番待ちがなく、配置の途中でもないときだけ `RENDER_DEPLOY_HOOK` を呼ぶ。生成中は呼ばずに待つ
   （待つ間も受付は止めない）。push から本番に入るまでは、空いていれば約4〜5分。
4. 同じコミットを自動で呼ぶのは1回だけ。一度動いた版にも呼ばない（`/data/.deploy-watch.json`）。
   Render で古い版へ戻したとき（Rollback）に、見張りが最新へ勝手に戻さないため。直したら新しいコミットを push する。
5. Hook の失敗は3回まで。以後は Render の Manual Deploy で入れる。

Hook を呼んでから Pre-deploy までの間（ビルド約1分半）に生成が始まった場合は、従来どおり保留して、終わってから
再試行する（このときだけ保留の失敗メールが1通出る）。本物の失敗（ビルド・テストの失敗など）は今までどおり届く。

確認: Render の Logs に `[deploy-watch] New commit xxxxxxx found on GitHub; deployment requested while no generation is running`、
Deploys の Trigger が `Deploy Hook` になる。起動時に `[deploy-watch] Watching <repo>@main for new commits` が出る。

## 生成中の更新

1. テストを通ったビルドだけが、既存SECRET_KEYで署名した停止準備リクエストを現在のサーバーに送る。
2. 新規生成・再生成・その他の変更受付を一時停止。閲覧・ログイン・ダウンロードは継続できる。
   待っている間（phase が `waiting`）は、採用・編集の指示・コメント・書き出しなどの短い保存（`SHORT_SAVES`）と、
   一括生成が続いている間の1枚の候補づくり（`ONE_IMAGE`）を受ける（2026-12-23〜。以前は長いと約40分、採用もできなかった）。
   入れ替えの直前（`sealed`）からは全部断る。画面は採用と編集の指示を預かり、新しい版が動いたら自動で保存する。
3. 実行中の変更リクエスト、背景の生成処理、queued/runningのジョブがなくなるまで待つ。
4. 既に完了していれば即配置。まだ実行中なら、この配置試行は**保留のため失敗表示**で終了する
   （Auto-Deploy を切った後は、Manual Deploy・環境変数の変更などでだけ起こる）。
   サーバー側が待機を継続し、完了後15秒以内（初回依頼後90秒以降）にHookで配置を自動再試行する。
   Renderの30分制限や待機中のpipeline minutes消費を避けるため、Render内で長時間sleepしない。
5. 再試行のビルドにも同じテストをかけ、最新の成功したコードに切り替える。
   配置中に新しい生成が入らないよう受付停止を永続化する。
6. 期待するコミットの新インスタンスが起動したら受付を再開する。30分たっても替わらない時は、今の版のまま受付を開け直す
   （下の「失敗・運用上の注意」）。

実行中かどうかは、このプロセスが受け持っている仕事だけで決める（2026-12-24〜。以前は全部の回の記録を読んでいて、
読めない記録や書き残した「生成中」が1つあるだけで、誰も使っていなくても更新が始まらなかった）。再生成はジョブのcompleted状態だけで
判定せず、HTTP処理の終了まで待つ。背景生成は完了状態を書いた後の最終保存まで保護する。
時間のかかる4つの操作（場面の直し・その修正・作り直し・素材の別案）を「受け付け → 問い合わせ」で
受けた時（2026-10-14・`studio_operations.py`）は、受け付けの応答の後も、裏の処理が結果を保存して
一覧から外れるまで「実行中」と扱う（`deploy_guard.jobs_busy_for` が `studio_operations.running_count()` を見る）。
再起動で止まった操作は、起動時と問い合わせの時に「中断」とし、作り直しの行・別案の受付を失敗に戻す（自動で作り直さない）。
再起動で止まった**一括生成**だけは、起動の約1分後に続きから1度だけ自動で再開する（`restart_followup.py`・2026-12-23〜。
できている画像は作り直さない。止めるには環境変数 `AUTO_RESUME_INTERRUPTED=0`）。
この仕組みは**1 worker**専用。workersやインスタンス数を増やす際は共有ロックへ変更が必要。

### 素材候補の操作結果（2026-12-20）

候補の追加・手直しに成功したときの応答には、その時点の全場面と候補台帳が含まれる。
`/data/operations/<操作番号>.json` は重複実行を防ぐため、同じ名前と2日間の保存期限を維持する。
64 KiB〜8 MiB の完了記録だけ、gzip と Base64 で元のファイルより小さくなるときに圧縮する。
新規保存時と active 起動後の旧記録の変換時に、仮ファイルを読み戻して展開し、全バイト一致後に差し替える。
旧記録の更新時刻は引き継ぐ。処理中・失敗・他の種類の操作・制作データは圧縮しない。

起動時の集計は Render のログで `[operation-storage]` を検索する。verified は検証して置き換えた件数。
original_bytes / packed_bytes はそのファイルサイズの合計、free_before / free_after はディスクの空きで、
他の書き込みやファイルシステムの割当の影響も受ける。errors がある場合は旧記録を残し、次回起動時に再確認する。
圧縮対応前のコードは新しい形式から元の応答を読めない。ロールバック時も
`operation_storage.read` を残し、完了済みの操作を再送しない。

## 失敗・運用上の注意

- OpenAI・Gemini画像生成は、HTTPレスポンスを遅延読込することでプロセス全体で最大4枚を同時に依頼する。OpenAIはSDKの `with_streaming_response`、Geminiは既存SDKの `HttpOptions.client_args` にHTTPX response hookを渡し、本文読込直前にメモリ枠を取得する。画像展開・保存は `image_memory.py` がcgroup上限に応じて制限し、512MBでは従来どおり同時1枚。画像サイズ・品質・モデルは変更しない。`IMAGE_REQUESTS_MAX` で1〜4へ縮小できる（512MBで4超は無効）。遅延読込非対応の旧クライアントは従来のメモリ枠を維持する。
- 一括生成・個別再生成・素材候補・グラフ清書は同じ画像処理枠を共有する。非同期待機がタイムアウトしてもHTTP処理と保存が終わるまで依頼枠を解放しない。レスポンス本文・SDKキャッシュは画像処理枠を返す前に破棄し、Pillow画像・参照バッファを閉じる。Linuxでは解放済みヒープをOSへ返す。
- 背景操作は既定4件を実行し、実行中＋順番待ちを合わせて24件まで受付（全利用者・全案件で共有）。同じ場面の重複拒否・操作IDの重複実行防止・既存採用の保持は継続する。`/version` の `image_generation` で実効上限・稼働中の依頼数・起動後ピークを確認できる。
- `display=hold/none` で画像・プロンプトのない行は、完了案件でも「画像未生成」の問題行にはしない。明示的な種類変更による新規生成は引き続き可能。
- 再開・個別再生成で既存画像を使う前に、画像構造とピクセルを最後まで検査する。書き込み途中の画像は `images_recovery_originals/<番号>.<SHA256>.<拡張子>` に元バイトを保全し、退避に失敗したら再生成を止める。生成画像は一時ファイルへの保存完了後に置き換え、書き込み中断で既存の完成画像を壊さない。
- 2026-10-20の誤った「プロンプトが見つかりません」失敗表示を直す場合は、停止中の対象案件をバックアップしてから `python scripts/repair_non_image_rows.py /data/output/<job_id>` で対象件数を確認する。`--apply` は対象スナップショットの追加バックアップを作り、既知の誤表示だけを `hold/none` に戻す。画像・原稿・プロンプト・採用情報には書き込まない。他の失敗や画像のある行は残す。

- Hookの通信失敗は最大3回だけ再試行する。秘密値をログに出さない。
- 入れ替えの直前に受付を止めた後、30分（`REOPEN_SECONDS`）たっても新しい版に替わらなければ、起動やビルドに失敗したと
  みて、今の版のまま受付を開け直す（2026-12-24〜。以前は人が気づいて出し直すまで、誰も使えなかった）。Render は起動の
  確認を約15分で打ち切るので、30分後には成否が決まっている。遅れて来た入れ替えも、Pre-deploy がもう一度聞きに来て、
  動いている仕事の終わりを待つ。同じコミットは自動では出し直さない。
  Renderの通知・Deploysを確認し、修正をmainへpushして再配置する。
- 更新を中止するときは、Renderで進行中・待機中の配置を全てキャンセルしたことを確認してから、
  Shellで `/data/.deploy-guard.json` を退避する。配置が走っている間に解除しない。
- 手動Restart、ディスク/環境変数の変更、サービスの停止は、このPre-deployを迂回する場合がある。
  先に `/data/.migration-readonly` を作り、進行中ジョブと変更リクエストの完了を確認する。
- Auto-Deploy を再びオンにすると、push のたびの保留の失敗メールが戻る。見張りは Auto-Deploy がオンでも
  Pre-deploy が来ている間は何もしないが、ビルドが失敗したコミットには2分後にもう1回だけ Hook を呼ぶ。
- 初回導入は既存サービスを受付停止し、実行中0件を確認した上で行う。
  このコードとHook設定が本番へ入るまでは自動配置を有効にしない。
- 旧darumaの受付停止・バックアップは、確認期間終了まで維持する。
- 通常のGitHub編集権限でコードを修正できる。Renderの契約管理権限は別で、スタッフへの
  共有ログインやAPIキーの受渡しは不要。
