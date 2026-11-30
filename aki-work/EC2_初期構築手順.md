# EC2 初期構築手順（SSH → Nginx → HTTPS）

- ファイル：`data/docs/EC2_初期構築手順_20261123_01.md`
- 作成日：2026-11-23
- 前提 OS：Amazon Linux 2023（`dnf`）。Ubuntu の場合は各ステップの注記を参照
- 前提：インスタンス起動済み・キーペア取得済み
- **対象インスタンス（確定値）**

  | 項目 | 値 |
  |---|---|
  | 秘密鍵 | `C:\rakuten\oyoo\.ssh\oyoo.pem`（Git Bash 表記：`/c/rakuten/oyoo/.ssh/oyoo.pem`） |
  | 接続先（IPv6） | `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5` |
  | ユーザー | `ec2-user`（Amazon Linux 2023 で**確認済み**）|

- 注意：**`oyoo.pem` は認証情報**。内容を本文や成果物に貼らない。`.gitignore` で `.ssh/` を除外済み
- 注意：IPv6 アドレスはこのインスタンス固有。対外公開の資料に転記しない

**ドメイン / DNS（2026-11-23 実測）**

| 項目 | 値 |
|---|---|
| ドメイン | **`oyoo.jp`** |
| DNS 管理 | **Route 53**（ホストゾーン `oyoo.jp`、NS: `ns-1236.awsdns-26.org` / `ns-861.awsdns-43.net` / `ns-164.awsdns-20.com` / `ns-1706.awsdns-21.co.uk`） |
| ドメイン登録 | お名前.com（**ネームサーバーの委任のみ**。DNS レコードは Route 53 で編集） |
| `oyoo.jp` AAAA | **`2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5`（TTL 300）登録済み** |
| `oyoo.jp` A | **なし**（旧 `150.95.255.38` は削除済み） |
| 委任状況 | ✅ `.jp` レジストリ → Route 53 に委任済み（`a.dns.jp` でも AWS NS を返す） |

> 補足：ごく初期は NS が `dns1/dns2.onamae.com`（旧ゾーン）で A=`150.95.255.38` だったため、
> certbot がその旧サーバーに検証に行って失敗していた。現在は Route 53 に切替済みで解消。
- 関連：`data/docs/EC2_パブリックIPv4削除とIPv6割当_20261123_01.md`

---

## 1. SSH 接続

1. **キーペアの権限を絞る**
   ```bash
   # Git Bash / WSL
   chmod 400 /c/rakuten/oyoo/.ssh/oyoo.pem
   ls -l /c/rakuten/oyoo/.ssh/oyoo.pem   # -r-------- になっていること
   ```
   ```bat
   :: cmd / PowerShell（Windows の ACL を継承解除して自分の読み取りのみに）
   icacls C:\rakuten\oyoo\.ssh\oyoo.pem /inheritance:r /grant:r "%USERNAME%:(R)"
   :: 名前指定の /remove は効かないことがある → SID 指定で消す
   icacls C:\rakuten\oyoo\.ssh\oyoo.pem /remove:g *S-1-5-32-545 *S-1-5-11
   ```
   - 権限が広いと `Bad permissions` / `WARNING: UNPROTECTED PRIVATE KEY FILE!` で接続拒否される
   - Git Bash の `chmod` は Windows ACL を変えないので、Windows の `ssh.exe` を使うなら `icacls` も実行する
   - 除外対象：`BUILTIN\Users`(S-1-5-32-545) / `NT AUTHORITY\Authenticated Users`(S-1-5-11)
   - 残すのは**所有者・Administrators・SYSTEM** だけ。確認：
     ```bat
     icacls C:\rakuten\oyoo\.ssh\oyoo.pem
     ```

2. **セキュリティグループで 22 番を開ける（IPv6）**
   - タイプ：SSH / プロトコル：TCP / ポート：22
   - 送信元：**自分の IPv6 アドレスの `/64` または `/128`**（例：`2001:db8:1234:5600::/64`）
   - 【要確認】作業端末が IPv6 で出られない場合、この経路では接続不可
     → 1) 接続元 IPv4 を一時許可 2) SSM Session Manager 3) 踏み台 のいずれかを選ぶ
   - 【要確認】IPv4 も残している場合は IPv4 用の 22 番許可が別途必要（`/32` で限定）

3. **接続する**

   **cmd / PowerShell（Windows 標準の ssh）**：Windows のパスで指定する
   ```bat
   ssh -i C:\rakuten\oyoo\.ssh\oyoo.pem ec2-user@2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5
   
   ssh -i "/Users/mingpiao/Downloads/eclipse-workspace/aki-work/aws/sljapan.pem" ec2-user@2406:da14:db0:a5fb:1399:882d:6ba:62d5
   ```

   **Git Bash / WSL**：`/c/...` 表記
   ```bash
   ssh -i /c/rakuten/oyoo/.ssh/oyoo.pem ec2-user@2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5
   ```

   - **`C:\rakuten\...` を cmd で `/c/rakuten/...` と書くと `Identity file ... not accessible` になる**（逆も同様）
   - `oyoo` フォルダーにいるなら相対パスでもよい：`ssh -i .ssh\oyoo.pem ec2-user@2406:...`
   - **`ssh` のホスト指定に `[ ]` は付けない**（URL に書くときだけ `[ ]` で囲む）
   - IPv6 を明示：`ssh -6 -i C:\rakuten\oyoo\.ssh\oyoo.pem ec2-user@2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5`
   - IPv4 で入る場合：`ssh -4 -i C:\rakuten\oyoo\.ssh\oyoo.pem ec2-user@【IPv4 or ホスト名】`
   - 初回はホスト鍵の確認が出るので内容を確認して `yes`
   - `@@@ WARNING: UNPROTECTED PRIVATE KEY FILE!` が出る場合（Windows の OpenSSH は ACL を見る）：
     ```bat
     icacls C:\rakuten\oyoo\.ssh\oyoo.pem /inheritance:r /grant:r "%USERNAME%:(R)"
     ```

4. **接続できたら OS を確認する**
   ```bash
   cat /etc/os-release
   whoami && hostname
   ip -6 addr show          # 接続に使った IPv6 が NIC に付いているか
   ```
   - Amazon Linux：`ec2-user` / Ubuntu：`ubuntu` / Debian：`admin`（違えばユーザー名を変える）

5. **初期アップデートを当てる**
   ```bash
   sudo dnf update -y        # Ubuntu: sudo apt update && sudo apt upgrade -y
   ```

6. **（任意）作業ユーザーを作る**
   ```bash
   sudo adduser 【ユーザー名】 && sudo usermod -aG wheel 【ユーザー名】
   sudo cp -r ~/.ssh/authorized_keys /home/【ユーザー名】/.ssh/ ...
   ```
   - 【要確認】`ec2-user` 直使いか、専用ユーザーを作るかは運用ルール次第

> つまずき
> - `Identity file ... not accessible: No such file or directory` → **パス表記の不一致**（cmd なら `C:\...`、Git Bash なら `/c/...`）
> - `Permission denied (publickey)` → ユーザー名（`ec2-user`）、鍵パス、SG の送信元を疑う
> - `Connection timed out` → **下の 1.5 で切り分ける**（SG が正しくても起きる）

### 1.5 `Connection timed out` の切り分け（IPv6）

**まず切り分け**：クライアント側か、AWS 側か。

```bash
# ① 自分の回線が IPv6 で出られるか（ここで失敗するなら PC/回線側の問題）
curl -6 -s --max-time 8 https://ifconfig.co

# ② 対象ポートへの TCP 到達性
python -c "import socket;socket.create_connection(('2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5',22),8);print('OPEN')"
```

① が OK で ② がタイムアウト → **AWS 側**。上から順に確認（上ほど可能性大）。

| # | 確認箇所 | 見るポイント | よくある原因 |
|---|---|---|---|
| 1 | インスタンス | 状態が `running` か | 停止中・terminated |
| 2 | **インスタンスのネットワーキング** | ENI に **IPv6 アドレスが表示されているか** | 「VPC に CIDR を付けただけ」で ENI 未割当 → 宛先不在で無応答 |
| 3 | サブネット | **IPv6 CIDR** が関連付いているか | サブネットへ `/64` を切り出していない |
| 4 | ルートテーブル | `::/0` → `igw-...`（または `eigw-...`） | IPv4 の `0.0.0.0/0` しか無い → 戻りパケットが行方不明 |
| 5 | ルートテーブルの関連付け | そのサブネットに**関連付いているか** | 別のサブネット用テーブルを見ている |
| 6 | ネットワーク ACL | カスタム ACL の場合、IPv6 の許可ルール | 既定 ACL 以外を使っていて IPv6 未定義 |
| 7 | OS 内 FW | `sudo systemctl status firewalld` / `ufw status` | 有効なら 22/tcp 許可 |
| 8 | sshd | `sudo ss -lntp \| grep :22` | sshd が IPv6 を listen していない（`ListenAddress ::`） |

**確認コマンド（自分の認証情報で実行）**

```bash
# 2. ENI に IPv6 が付いているか
aws ec2 describe-instances --instance-ids i-xxxxxxxxxxxxxxxxx \
  --query 'Reservations[].Instances[].{State:State.Name,Subnet:SubnetId,ENI:NetworkInterfaces[].{Id:NetworkInterfaceId,V6:Ipv6Addresses}}' \
  --output json

# 3. サブネットに IPv6 CIDR があるか
aws ec2 describe-subnets --subnet-ids subnet-xxxxxxxx \
  --query 'Subnets[].Ipv6CidrBlockAssociationSet' --output json

# 4-5. サブネットのルートテーブルに ::/0 があるか
aws ec2 describe-route-tables --filters Name=association.subnet-id,Values=subnet-xxxxxxxx \
  --query 'RouteTables[].Routes[?DestinationIpv6CidrBlock!=`null`]' --output json

# 6. NACL
aws ec2 describe-network-acls --filters Name=association.subnet-id,Values=subnet-xxxxxxxx \
  --query 'NetworkAcls[].Entries[?Ipv6CidrBlock!=`null`]' --output json
```

**入る手段が無い場合**：以下のいずれかで一時的に入って 7-8 を確認する。

1. 一時的に**パブリック IPv4 を割り当てて IPv4 で SSH**（後で外す）
2. **SSM Session Manager**（エージェント導入済みなら IPv6 無しでも入れる）
3. **EC2 Instance Connect**
4. シリアルコンソール

> 【要確認】`ping6` での疎通確認は不可。SG に ICMPv6 を許可していない限り、
> 到達していても timeout になる（TCP の到達確認で判断する）。

### 1.6 切り分け記録（2026-11-23 実測）

| 項目 | 結果 | 判定 |
|---|---|---|
| クライアントの IPv6 到達性 | `curl -6 https://ifconfig.co` → `2001:268:7397:...` | ✅ OK |
| SG `launch-wizard-1` インバウンド | 22 `::/0`、443 `::/0` | ✅ OK |
| ENI の IPv6 割当 | `eni-0f9ed8495cd661d6b` に `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5` | ✅ OK |
| インバウンドの TCP 22 | タイムアウト（8 sec） | ❌ NG |
| インスタンス | `running`、`ap-northeast-1d`、`subnet-0918eaef10ea0b93c`、`vpc-0fb4ff6928dc67902` | – |
| パブリック IPv4 | なし（IPv6 のみで公開する構成） | – |
| VPN/IGW | `igw-02b2f2e3cc04e2661` アタッチ済み、VPC の IPv6 CIDR `2406:da14:6f:d600::/56` | – |
| ルートテーブル | `rtb-02b6ee2ca34e8cc74`（メイン）のルートは **3 件のみ**：`2406:da14:6f:d600::/56 local` / `0.0.0.0/0 → igw` / `172.31.0.0/16 local` | ❌ **`::/0` が無い**（原因確定） |
| 再テスト（ルート確認前） | 依然タイムアウト | ❌ NG |

**解決（2026-11-23）**：以下 2 点の修正で SSH 接続成功。

1. ルートテーブルに **`::/0` → `igw-02b2f2e3cc04e2661`** を追加（IPv4 の `0.0.0.0/0` はそのまま）
2. 鍵の ACL から **`BUILTIN\Users`(S-1-5-32-545) / `Authenticated Users`(S-1-5-11)** を除去
   （名前指定の `/remove` は 0 件で効かず、**SID 指定**で成功）

接続確認結果：

| 項目 | 値 |
|---|---|
| OS | Amazon Linux 2023 |
| ログインユーザー | `ec2-user`（確定） |
| NIC の IPv6 | `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5/128 scope global dynamic noprefixroute` |
| SSH | Windows(cmd) / Git Bash 両方で成功 |

→ **ENI と SG は正常なので、残る容疑は「サブネットのルートテーブルに `::/0` → IGW が無い」**（パブリック IPv4 も無いため、経路はこれ 1 本しかない）。

**原因確定（2026-11-23）**：`rtb-02b6ee2ca34e8cc74` のルートは次の 3 件だけで、**`::/0` → IGW が存在しない**。
IPv6 の `local`（/56）は VPC 内しか通さないため、外部からの SYN は戻り経路を作れず timeout になる。

| 送信先 | ターゲット | 状態 |
|---|---|---|
| `2406:da14:6f:d600::/56` | local | アクティブ |
| `0.0.0.0/0` | `igw-02b2f2e3cc04e2661` | アクティブ（**IPv4 のみ**） |
| `172.31.0.0/16` | local | アクティブ |

対応：VPC コンソール → ルートテーブル → `rtb-02b6ee2ca34e8cc74` → 「ルートを編集」→ ルートを追加
→ 送信先 `::/0` / ターゲット：インターネットゲートウェイ `igw-02b2f2e3cc04e2661` → 保存

```bash
aws ec2 create-route --route-table-id rtb-02b6ee2ca34e8cc74 \
  --destination-ipv6-cidr-block ::/0 --gateway-id igw-02b2f2e3cc04e2661
```

> 【要確認】それでも通らない場合は NACL → OS 内 (`firewalld` / `sshd` の `ListenAddress ::`) の順に進む。
> インスタンスの中を見るには、一時的にパブリック IPv4 を付けて IPv4 で SSH するのが最短。

**2 つ目の容疑：OS 側が IPv6 を認識していない**

ENI に IPv6 が付いていても、**ゲスト OS 側でアドレスが設定されていないと応答しない（＝timeout）**。
特に「後から ENI に IPv6 を追加した」場合は、DHCPv6 の取得が走っていないことがある。

- 確認：`ip -6 addr show`、`ip -6 route`
- 対処：インスタンス再起動（ENI の IPv6 は保持される）、または OS 内で DHCPv6 再取得
- 中を見る手段：一時的にパブリック IPv4 を割り当てて IPv4 で SSH（確認後は外す）

> 【要確認】`0.0.0.0/0` → IGW を削除するか【任意】。
> パブリック IPv4 が無いインスタンスは**もともと IPv4 で外に出られない**（IGW はパブリック IP/EIP の変換を伴う通信しか通さない）ので、
> 残しても害はない。IPv6 のみの構成を明示したいなら削除してよいが、\
> 将来 EIP を付けたり IPv4 で外に出る要件が出たら復活させる。削除は必須ではない。

---

## 2. Nginx 導入

1. **インストールする**
   ```bash
   sudo dnf install -y nginx     # Ubuntu: sudo apt install -y nginx
   ```

2. **バージョンを確認する**
   ```bash
   nginx -v
   ```

3. **起動して自動起動を有効化する**
   ```bash
   sudo systemctl start nginx
   sudo systemctl enable nginx
   sudo systemctl status nginx --no-pager
   ```

4. **ローカルで疎通確認する**
   ```bash
   curl -I http://localhost
   ```

5. **セキュリティグループで 80 番を開ける**（HTTP。HTTPS は 3 章で 443 を開ける）
   - 既定の `0.0.0.0/0` / `::/0` は範囲を確認してから。社内限定なら送信元 CIDR を指定

6. **外部から確認する**
   - IPv6 で：`curl -6 -I http://[2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5]/`
     （**URL に IPv6 を書くときは `[ ]` で囲む**）
   - ブラウザも `http://[2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5]/`

7. **設定ファイルの場所を覚える**

   | 用途 | パス |
   |---|---|
   | メイン設定 | `/etc/nginx/nginx.conf` |
   | サイト個別設定 | `/etc/nginx/conf.d/*.conf` |
   | ドキュメントルート（既定） | `/usr/share/nginx/html` |
   | アクセスログ | `/var/log/nginx/access.log` |
   | エラーログ | `/var/log/nginx/error.log` |

8. **設定を変更したら必ず構文チェック → 再読込**
   ```bash
   sudo nginx -t && sudo systemctl reload nginx
   ```

> つまずき：画面が出ない → `sudo ss -lntp | grep nginx`、SG の 80 番、`firewalld` の状態を確認

---

## 2.5 公開ディレクトリを `/home/ec2-user/oyoo` にする（任意）

既定は `/usr/share/nginx/html`。`/home/ec2-user/oyoo` を配信したい場合の手順。

**落とし穴**：`/home/ec2-user` は `700`（本人のみ）。nginx ワーカー（ユーザー `nginx`）は通過できず **403** になる。
`chmod 755` でも動くが、ホームを他者に開けずに済む **ACL** を推奨。

```bash
# 1) nginx にホームディレクトリの「通過」だけを許す（700 のまま）
sudo setfacl -m u:nginx:x /home/ec2-user
# 2) サイトディレクトリの読み取りを許す
sudo setfacl -R -m u:nginx:rX /home/ec2-user/oyoo
# 3) nginx の root を変更
sudo sed -i 's#root /usr/share/nginx/html;#root /home/ec2-user/oyoo;#' /etc/nginx/conf.d/app.conf
sudo nginx -t && sudo systemctl reload nginx
```

確認：

```bash
getfacl -p /home/ec2-user | grep nginx      # user:nginx:--x
curl -6 -s -o /dev/null -w "%{http_code}\n" https://oyoo.jp/   # 200
ls -l /home/ec2-user/oyoo
```

| 注意 | 内容 |
|---|---|
| 403 になる | ホームの `700` が原因。ACL か `chmod 711` で解決 |
| SELinux | AL2023 は既定 `Permissive`（ブロックしない）。Enforcing なら `sudo chcon -R -t httpd_sys_content_t /home/ec2-user/oyoo` |
| 置いてはいけないもの | `.pem` / `.env` / 設定ファイル。**Web から取得可能になる** |
| 反映 | 静的ファイルは置くだけで反映（reload 不要）。nginx 設定変更時は `nginx -t && reload` |
| ローカルから編集 | `sftp -i C:\rakuten\oyoo\.ssh\oyoo.pem ec2-user@oyoo.jp` または WinSCP |
| 推奨構成 | 本来は `/var/www/<site>` が定石。ホーム直下は権限事故が起きやすい |

> 副次的に nginx の `root` を変えるので、`certbot --nginx` の自動設定（ssl 行）には影響しない。
> ただし後で `certbot` を再実行した際は `root` 行が保持されているか確認する。

---

## 3. HTTPS 設定（公開用・CA 署名証明書）

**「公開」の条件：次の 3 つが揃って初めて成立する**

| # | 条件 | 現在の状態（2026-11-23 実測） |
|---|---|---|
| 1 | ドメインがこのサーバーを指している（DNS） | ❌ `oyoo.jp` A = `150.95.255.38`（別サーバー）。AAAA 未登録 |
| 2 | 80 / 443 が外部から届く（SG・NACL・OS） | ❌ **SG は 22 と 443 のみ。80 が未許可**（443 は refused=経路OK/リスナーなし、80 は timeout=SG でドロップ） |
| 3 | **CA 署名の証明書**（Let's Encrypt 等） | ✅ **取得成功（2026-11-23）** → 3.11 |

> 自己署名証明書は 3 を満たさないため**公開不可**（末尾の「付録：検証専用」参照）。
> 公開するなら **SG 80 開放 → DNS → 証明書 → nginx 443** の順で進める。

### 3.0 失敗記録と原因（2026-11-23）

実行したコマンド：`sudo certbot --nginx -d oyoo.jp`

```
Domain: oyoo.jp
Type:   unauthorized
Detail: 150.95.255.38: Error reading HTTP response body: reader size limit exceeded
```

| 原因 | 内容 | 対処 | 状態 |
|---|---|---|---|
| **1. DNS が旧ゾーンだった** | 当時 NS は `dns1/dns2.onamae.com` で、`oyoo.jp` A = `150.95.255.38`。Let's Encrypt がその旧サーバーに検証に行った | Route 53 にホストゾーンを作成し、レジストラ（お名前.com）の NS を AWS NS に委任。AAAA を登録し A は持たない | ✅ 解消 |
| **2. SG で 80 が閉塞** | SG のインバウントは `22` と `443` のみ。IPv6 の TCP 80 は **timeout**（443 は refused = 経路は通る） | SG に **HTTP 80** を追加（送信元 `::/0`） | ✅ 解消 |
| **3. nginx が IPv6 を listen していない** | `app.conf` が `listen 80;` のみで、IPv6 リクエストが `nginx.conf` の既定サーバー（`server_name _`）に落ち、ACME チャレンジが **404** | `listen [::]:80;` を追加（443 も `listen [::]:443 ssl;`） | ❌ 未対応 |

現在の DNS 解明結果：

```
oyoo.jp AAAA = 2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5   （8.8.8.8 / 権威 NS とも一致）
oyoo.jp A    = （なし）
```

> nginx 自体は `[::]:80` で LISTEN 済み（確認済み）。**残るブロッカーは SG の 80 だけ**。
> certbot は失敗時に nginx 設定を元に戻すので、`app.conf` は変更されていない。

**方針：`certbot --nginx` で取得から nginx 反映まで行う**

`sudo certbot --nginx -d oyoo.jp` により、証明書の取得・`ssl` 設定の追記・301 リダイレクト・nginx のリロードまで自動で行われる。
（設定を自分で管理したい場合だけ、末尾の「参考」にある `certonly` を使う）

---

### 3.1 DNS でこのサーバーを指す（`oyoo.jp` を IPv6 で公開）

**DNS は Route 53**（ホストゾーン `oyoo.jp`）。お名前.com は**ドメイン登録と NS 委任のみ**で、
レコード編集は **Route 53 コンソール**で行う（お名前.com の DNS レコード画面ではない）。

| レコード | 設定 | 値 |
|---|---|---|
| `oyoo.jp` AAAA | シンプルルーティング | `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5` / TTL 300 |
| `oyoo.jp` A | **作成しない**（IPv4 は使わない） | – |

**状態：登録済み・委任済み（設定不要）**

何が起きるか（承知しておくこと）：

- **IPv6 で接続できる利用者だけが見える**（IPv4 のみの回線・端末からは到達不可）
- 旧サーバー（`150.95.255.38`）のサイトは `oyoo.jp` では見えない（旧ゾーンの A は使われない）
- 切戻しは「AAAA を削除し、旧ゾーンの A `150.95.255.38` を戻す」

注意：
- **SG の 80 開放（3.0 原因2）が残作業**
- 反映確認は `dig`（下記 3.2）

### 3.2 Route 53 でのレコード確認

コンソール：Route 53 → ホストゾーン → `oyoo.jp` → レコード

- `oyoo.jp` / `AAAA` / シンプル / `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5` / TTL 300 → これがあればOK
- `A` レコードは無し
- `NS` は `ns-1236.awsdns-26.org` 等 4 本（レジストラ側も同じ値で委任されていること）

CLI（Route 53）：

```bash
aws route53 list-resource-record-sets --hosted-zone-id <ZONE_ID> \
  --query 'ResourceRecordSets[].[Name,Type,ResourceRecords[].Value]' --output table
```

反映確認（EC2 / 手元どちらでも）：

```bash
# 権威 NS に直接聞くと、キャッシュの影響を受けない
sudo dnf install -y bind-utils   # 済んでいれば不要（dig 自体に sudo は不要）
dig @ns-1236.awsdns-26.org oyoo.jp AAAA +short   # → 2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5
dig @ns-1236.awsdns-26.org oyoo.jp A    +short   # → 空
dig +short oyoo.jp AAAA                          # → パブリックキャッシュ経由でも同じ値
```

### 3.3 Nginx で 80 番を受ける（ACME 認証用）

> 前提：**SG で 80 を開放済み**であること（3.0 の原因2）。
> 確認：外部から `curl -s -o /dev/null -w "%{http_code}" -H "Host: oyoo.jp" "http://[2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5]/"` が 200/404 を返す（timeout なら SG 未開放）

```nginx
server {
    listen 80;
    listen [::]:80;          # ← IPv6。これが無いと IPv6 の検証は既定サーバーに落ちて 404
    server_name oyoo.jp;
    root /usr/share/nginx/html;
    index index.html;
}
```

```bash
sudo nginx -t && sudo systemctl reload nginx
```

> ⚠【重要な落とし穴】`listen 80;` だけだと **IPv4 のみバインド**される。
> `/etc/nginx/nginx.conf` の既定サーバーが `listen [::]:80; server_name _;` を持っていると、
> **IPv6 で来たリクエストは既定サーバーにマッチして 404** になる（Let's Encrypt は IPv6 で検証に来る）。
> 443 のブロックも同様に `listen [::]:443 ssl;` が必要。
> 確認：`sudo ss -lntp | grep :80` で `[::]:80` が出ていること。

> ヒアドキュメント（`tee <<'EOF'`）は貼り付けで失敗しやすい。**`EOF` は行頭に置く**か、`nano` を使う。
> `sudo nano /etc/nginx/conf.d/app.conf`

### 3.4 証明書を取得して nginx に反映する

```bash
sudo dnf install -y certbot python3-certbot-nginx
sudo certbot --nginx -d oyoo.jp
```

- メールアドレス入力 → 規約同意 → **HTTP→HTTPS リダイレクトを有効化**を選択
- certbot が `app.conf` に `ssl` 設定と 301 リダイレクトを自動追記し、nginx をリロードする
- 生成物の確認（中身は表示・保存しない）
  ```bash
  sudo ls -l /etc/letsencrypt/live/oyoo.jp/
  ```

> 【要確認】`Challenge failed` の原因はほぼ **DNS がこのサーバーを指していない**。
> 3.1〜3.2 を先に済ませる（今の A レコードは `150.95.255.38` を向いている）。

### 3.5 反映結果を確認する（certbot が追記する内容）

```bash
sudo cat /etc/nginx/conf.d/app.conf
```

期待する形（certbot がこのとおりに書く。自分で後から整えてもOK）：

```nginx
server {
    listen 80;
    server_name oyoo.jp;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    http2 on;
    server_name oyoo.jp;
    ssl_certificate     /etc/letsencrypt/live/oyoo.jp/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/oyoo.jp/privkey.pem;
    root /usr/share/nginx/html;
    index index.html;
}
```

- 手動で整える場合：`sudo nano /etc/nginx/conf.d/app.conf` → 編集 → `sudo nginx -t && sudo systemctl reload nginx`

### 3.6 反映して検証する

```bash
sudo nginx -t && sudo systemctl reload nginx
```

```bash
# サーバー上で
curl -I https://oyoo.jp
curl -I http://oyoo.jp          # 301 で https へ
echo | openssl s_client -servername oyoo.jp -connect oyoo.jp:443 2>/dev/null | openssl x509 -noout -dates -issuer
```

```bash
# 外部（手元の PC）から
curl -6 -I https://oyoo.jp
openssl s_client -servername oyoo.jp -connect oyoo.jp:443 </dev/null 2>/dev/null | grep -E "Verify return code|verify error"
```

- `Verify return code: 0 (ok)` が出れば**ブラウザでも警告なし**
- `issuer` が Let's Encrypt（`C=US, O=Let's Encrypt, CN=R1x` など）になっていること

### 3.7 自動更新を確認する

`--nginx` は更新後に nginx をリロードする仕組みも自動で組み込むので、**hook の自作は不要**。確認だけ行う。

```bash
systemctl list-timers | grep certbot
sudo certbot renew --dry-run
```

- Let's Encrypt は **90 日有効**。`--dry-run` が成功すれば自動更新の経路は OK
- nginx を手動で大きく変更した場合は `sudo certbot renew --dry-run` を都度実行して壊れていないことを確認

### 3.8 HSTS は公開が安定してから

- `curl -I http://...` が 301 になっていることを確認した後で判断
- **HSTS は全サブドメインに影響**するため、サブドメイン公開（案A）では特に慎重に
- 導入時のみ nginx に追加：
  ```nginx
  add_header Strict-Transport-Security "max-age=31536000" always;
  ```

### 3.9 公開判定チェックリスト

- [ ] `dig +short <ドメイン> AAAA` がこのサーバーの IPv6 を返す
- [ ] `curl -I https://<ドメイン>` が **200** を返す
- [ ] `openssl s_client ... | grep "Verify return code"` が **0 (ok)**
- [ ] `curl -I http://<ドメイン>` が **301**（https へ）
- [ ] `sudo certbot renew --dry-run` が成功
- [ ] `systemctl status nginx` が active、`enable` 済み
- [ ] SG は 80/443 のみ開放（22 は接続元 CIDR 制限）
- [ ] 既存サイト（案Aの場合は `oyoo.jp`）が**従来どおり表示される**
- [ ] 証明書・秘密鍵の中身を成果物・ログ・チャットに貼っていない

### 3.11 完了記録（HTTPS 公開 2026-11-23）

`sudo certbot --nginx -d oyoo.jp` → 既存証明書の再配備（"1: Attempt to reinstall"）で完了。

| 項目 | 結果（外部から実測） |
|---|---|
| `https://oyoo.jp` | **200 OK**（`Server: nginx/1.30.7`） |
| `http://oyoo.jp` | **301 Moved Permanently** → https |
| 証明書の発行者 | **Let's Encrypt（`C=US, O=Let's Encrypt, CN=YE1`）** |
| 有効期間 | `notBefore=Nov 23 10:52:14 2026` / `notAfter=Feb 21 10:52:13 2027`（約 90 日） |
| 証明書パス | `/etc/letsencrypt/live/oyoo.jp/fullchain.pem` / `privkey.pem` |
| リスニング | `0.0.0.0:80` / `[::]:80` / `0.0.0.0:443` / `[::]:443` |
| 自動更新 | `certbot renew --dry-run` → **all simulated renewals succeeded** |
| DNS | `oyoo.jp AAAA` = `2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5` / A なし（Route 53） |

**最終確認コマンド**

```bash
curl -6 -I https://oyoo.jp                  # HTTP/2 200
curl -6 -I http://oyoo.jp                   # 301
sudo certbot renew --dry-run                # 成功
sudo nginx -T | grep -n "listen\|server_name" | head
```

> 注意：手元の古い OpenSSL（1.1.1 等）で `Verify return code: 20 (unable to get local issuer certificate)` が出る場合がある。
> これはクライアント側の CA ストアが新しい中間証明書（YE1）を知らないためで、**ブラウザや curl では警告なく通る**（curl が 200 を返すことで確認できる）。

**つまずいた点と解消（この手順に反映済み）**

| # | 症状 | 原因 | 解消 |
|---|---|---|---|
| 1 | `Identity file ... not accessible` | cmd で Git Bash 用パス（`/c/...`）を指定 | `C:\...` に修正 |
| 2 | SSH が `Connection timed out` | ルートテーブルに `::/0` → IGW が無い | `rtb-...` に `::/0` を追加 |
| 3 | `UNPROTECTED PRIVATE KEY FILE` | 鍵の ACL に `BUILTIN\Users` / `Authenticated Users` | `icacls /remove:g *S-1-5-32-545 *S-1-5-11` |
| 4 | certbot が `150.95.255.38` へ検証 | DNS が旧ゾーン（お名前.com DNS）だった | Route 53 へ委任＋AAAA 登録（A なし） |
| 5 | certbot が `404` | nginx が IPv6 を listen していない（`listen 80;` のみ） | `listen [::]:80;` を追加 |

---

### 参考：他の取得方法

| 方法 | コマンド | 設定書換 | 自動更新 | 備考 |
|---|---|---|---|---|
| **本手順（推奨）** | `sudo certbot --nginx -d oyoo.jp` | **certbot が書換** | ✅（自動） | 取得〜nginx 反映まで自動。手間最小 |
| 取得だけ | `sudo certbot certonly --nginx -d oyoo.jp` | 自分で書く | ✅（hook 自作） | 設定を自分で管理したい場合 |
| 全手動 | `sudo certbot certonly --manual --preferred-challenges dns -d oyoo.jp` | 自分で書く | ❌ 手動 | 80 番を公開できない場合 |
| 商用証明書 | CA から購入 → ファイル配置 | 自分で書く | 手動 | OV/EV 等の要件がある場合 |
| ACM（AWS） | ALB / CloudFront に付与 | – | 自動 | **EC2 直付け不可**。ALB が必須 |

### 付録：自己署名証明書（検証専用・公開不可）

ブラウザに**警告が出る**ため公開サイトには使えない。DNS を変えずに HTTPS の動作確認だけしたい場合に使う。

```bash
sudo mkdir -p /etc/nginx/ssl
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout /etc/nginx/ssl/oyoo.key \
  -out    /etc/nginx/ssl/oyoo.crt \
  -subj "/CN=oyoo.jp" \
  -addext "subjectAltName=DNS:oyoo.jp,IP:2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5"
chmod 600 /etc/nginx/ssl/oyoo.key
```

```bash
curl -k -I "https://[2406:da14:6f:d62d:f1ee:9dbf:24c6:9ef5]/"   # -k は警告無視
```

| 注意 | 内容 |
|---|---|
| ブラウザ警告 | `NET::ERR_CERT_AUTHORITY_INVALID`。閲覧者に配布するサイトには不可 |
| SAN 必須 | `-addext "subjectAltName=..."` が無いと最近のブラウザは接続拒否 |
| 秘密鍵 | `/etc/nginx/ssl/oyoo.key` は 600。外部に出さない |
| 更新 | 365 日で切れる。自動化は自前 |
| 公開への移行 | DNS を向けて `certbot certonly` に差し替える（3.1〜3.6） |

## 最後に確認すること

- [ ] SSH は**送信元 CIDR 制限**で入れている（IPv6 は `/64` 以下に絞る）
- [ ] `sudo dnf update -y` 実行済み（カーネル更新時は再起動）
- [ ] Nginx は `enable` 済み（再起動後も自動起動）
- [ ] `https://` で表示でき、`http://` はリダイレクトされる
- [ ] 証明書の自動更新が動く（`--dry-run` 成功）
- [ ] 443/80 以外の不要ポートを SG で閉じている
- [ ] `.ssh/oyoo.pem` の中身を成果物・ログ・コミットに残していない（`.gitignore` 登録済み）

## 未確定（要確認）

- [ ] DNS 管理主体：Route 53（確認済み）／変更はホストゾーン `oyoo.jp` で行う
- [ ] AAAA レコード公開済み（2026-11-23、未使用の旧 A は削除済み）
- [ ] 配信対象：静的ファイルのみ / リバースプロキシ（後段アプリ）か
- [ ] HSTS の導入可否
- [ ] 証明書方式：商用証明書（OV/EV）への差し替え要否
- [ ] SG の 80 を恒常開放するか（更新時だけ開ける運用にするか）
- [ ] SSH 22 の送信元を `::/0` から自分の `/64` に絞る

### 確定済み（2026-11-23）

- ✅ OS：Amazon Linux 2023
- ✅ ログインユーザー：`ec2-user`
- ✅ 接続元端末の IPv6 到達性：あり
- ✅ 秘密鍵：`C:\rakuten\oyoo\.ssh\oyoo.pem`（ACL 修正済み）
- ✅ HTTPS 公開：`https://oyoo.jp` 200 / Let's Encrypt 証明書 / 自動更新 dry-run 成功（3.11）
- ✅ DNS：Route 53 ホストゾーン `oyoo.jp`、AAAA のみ（IPv6 専用公開）
