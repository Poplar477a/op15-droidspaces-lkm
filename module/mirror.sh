#!/system/bin/sh
# Droidspaces 容器维护: 换源 / DNS / 查看
# 用法:
#   mirror.sh list
#   mirror.sh mirror [auto|ustc|tuna|ali|huawei]   (默认 auto: 自动测速选最快)
#   mirror.sh dns
#   mirror.sh all    [auto|ustc|tuna|ali|huawei]
#   mirror.sh src    [容器名]        查看容器软件源
#
# 两种 rootfs 模型: A) Containers/<name>/rootfs/etc  B) Containers/<name>/rootfs.img loop 挂到 /mnt/Droidspaces/<name>
# B 只在挂载点精确匹配且 loop backing_file 指向本容器镜像时才写，验证不了就拒绝，绝不猜挂载点。
BASE=/data/local/Droidspaces/Containers
MPB=/mnt/Droidspaces
MI=/proc/self/mountinfo
BLK=/sys/dev/block
ACT=${1:-mirror}
MIR=${2:-auto}
ONLY=${3:-}
D1=223.5.5.5
D2=119.29.29.29

ubu_of(){ case "$1" in
  tuna)   echo https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports ;;
  ali)    echo https://mirrors.aliyun.com/ubuntu-ports ;;
  huawei) echo https://repo.huaweicloud.com/ubuntu-ports ;;
  *)      echo https://mirrors.ustc.edu.cn/ubuntu-ports ;;
esac }
deb_of(){ case "$1" in
  tuna)   echo https://mirrors.tuna.tsinghua.edu.cn/debian ;;
  ali)    echo https://mirrors.aliyun.com/debian ;;
  huawei) echo https://repo.huaweicloud.com/debian ;;
  *)      echo https://mirrors.ustc.edu.cn/debian ;;
esac }
py_of(){ case "$1" in
  ali)    echo https://mirrors.aliyun.com/pypi/simple ;;
  huawei) echo https://repo.huaweicloud.com/repository/pypi/simple ;;
  *)      echo https://pypi.tuna.tsinghua.edu.cn/simple ;;
esac }

val(){ sed -n "s/^$1=//p" "$2" 2>/dev/null | head -1 | tr -d '"\r'; }

# 容器名可以安全拼进路径吗（config 里的 name 来自外部输入）
safe_name(){ case "$1" in
  ""|.|..|*/*) return 1 ;;
  *) return 0 ;;
esac }

# 正规化失败必须报出来，不能把未正规化的原文当成安全路径继续用
npath(){
  p=$(realpath "$1" 2>/dev/null) || p=""
  [ -n "$p" ] || p=$(readlink -f "$1" 2>/dev/null) || p=""
  [ -n "$p" ] || return 1
  printf '%s\n' "$p"
}

# $1=挂载点绝对路径 -> 输出 mountinfo 里匹配它的设备号（可能多行）
mi_hits(){
  [ -r "$MI" ] || return 1
  awk -v want="$1" '
function dec(s,  r, i, c, v, d) {
  r = ""; i = 1
  while (i <= length(s)) {
    c = substr(s, i, 1)
    if (c == "\\" && i + 3 <= length(s)) {
      v = 0
      for (d = 1; d <= 3; d++) v = v * 8 + index("01234567", substr(s, i + d, 1)) - 1
      r = r sprintf("%c", v); i += 4
    } else { r = r c; i++ }
  }
  return r
}
{ if (dec($5) == want) print $3 }' "$MI" 2>/dev/null
}

loop_backing(){  # $1=major:minor -> 该块设备所属 loop 的镜像路径
  f="$BLK/$1/loop/backing_file"
  [ -r "$f" ] || return 1
  head -1 "$f" 2>/dev/null
}

# 结果写进全局而不是命令替换：调用处在同一 shell 里读 CTR_*；子 shell 只用于隔离写入，靠退出码汇总。
# CTR_REJ=1 = 挂载找到但镜像身份对不上（算失败不是跳过）；CTR_IMG 供 pin_root 写入前复查。
ctr_root(){
  c="${1%/}"
  CTR_ROOT=""; CTR_ERR=""; CTR_REJ=0; CTR_IMG=""; seen=""
  if [ -d "$c/rootfs/etc" ]; then CTR_ROOT="$c/rootfs"; return 0; fi
  [ -f "$c/rootfs.img" ] || return 1
  img=$(npath "$c/rootfs.img") || { CTR_ERR="无法正规化 $c/rootfs.img"; CTR_REJ=1; return 1; }
  cn=$(val name "$c/container.config")
  safe_name "$cn" || cn=""
  b=$(basename "$c")
  CTR_ERR="容器未运行，rootfs.img 未挂载到 $MPB/$b"
  hit_n=0
  for cand in "$MPB/$cn" "$MPB/$b"; do
    case "$cand" in "$MPB"|"$MPB/") continue ;; esac
    case " $seen " in *" $cand "*) continue ;; esac
    seen="$seen $cand"
    want=$(npath "$cand") || { CTR_ERR="无法正规化 $cand"; CTR_REJ=1; return 1; }
    [ -d "$want/etc" ] || continue
    hits=$(mi_hits "$want")
    [ -n "$hits" ] || continue
    k=$(printf '%s\n' "$hits" | grep -c .)
    if [ "$k" != 1 ]; then
      CTR_ERR="挂载点 $want 有 $k 条挂载记录，无法确定镜像身份"
      CTR_REJ=1
      return 1
    fi
    bk=$(loop_backing "$hits") || {
      CTR_ERR="$want 不是 loop 挂载，无法验证镜像身份"; CTR_REJ=1; return 1; }
    bkp=$(npath "$bk") || { CTR_ERR="无法正规化 $bk"; CTR_REJ=1; return 1; }
    if [ "$bkp" != "$img" ]; then
      CTR_ERR="$want 挂的镜像不是 $b/rootfs.img，拒绝写入"
      CTR_REJ=1
      return 1
    fi
    hit_n=$((hit_n+1)); hit_root="$want"
  done
  # 配置名和目录名各命中一次且都是这块镜像时无法确定写哪个，宁可拒绝
  if [ "$hit_n" != 1 ]; then
    [ "$hit_n" = 0 ] && return 1
    CTR_ERR="$MPB 下有 $hit_n 个挂载点都指向 $b/rootfs.img，无法确定写入目标"
    CTR_REJ=1
    return 1
  fi
  CTR_ROOT="$hit_root"
  CTR_IMG="$img"
  return 0
}

# 写入前重新确认 CTR_ROOT 仍是那块镜像的挂载，防止验证后 img 被卸载写进裸目录
pin_root(){
  [ -n "$CTR_ROOT" ] || { WERR="尚未确定 rootfs"; return 1; }
  [ -n "$CTR_IMG" ] || return 0
  hits=$(mi_hits "$CTR_ROOT") || hits=""
  k=$(printf '%s\n' "$hits" | grep -c .)
  [ "$k" = 1 ] || { WERR="$CTR_ROOT 的挂载记录已消失或有歧义"; return 1; }
  bk=$(loop_backing "$hits") || { WERR="$CTR_ROOT 已不是 loop 挂载"; return 1; }
  bkp=$(npath "$bk") || { WERR="无法正规化 $bk"; return 1; }
  [ "$bkp" = "$CTR_IMG" ] || { WERR="$CTR_ROOT 挂的镜像已变化"; return 1; }
  return 0
}

# 写入只能在已 cd 进去的 rootfs 内：$1 是相对 ROOT_PIN 的目录，逐级拒软链接后用 -ef 比 inode，
# 因为目录被换名重建后路径字符串已不可信，cwd 才是持有的引用。
guard_dir(){  # $1=目录（相对 ROOT_PIN）
  [ -n "$ROOT_PIN" ] || { WERR="尚未进入已核实的 rootfs"; return 1; }
  case "$1" in ""|/*) WERR="路径不合规: ${1:-（空）}"; return 1 ;; esac
  case "/$1/" in */../*) WERR="路径含 ..: $1"; return 1 ;; esac
  p=""; rest="$1"
  while [ -n "$rest" ]; do
    case "$rest" in
      */*) seg="${rest%%/*}"; rest="${rest#*/}" ;;
      *) seg="$rest"; rest="" ;;
    esac
    if [ -n "$p" ]; then p="$p/$seg"; else p="$seg"; fi
    [ -L "$p" ] && { WERR="路径 $p 是软链接，拒绝写入"; return 1; }
  done
  [ -d "$1" ] || { WERR="目录 $1 不存在或不是目录"; return 1; }
  [ "$ROOT_PIN/$1" -ef "$1" ] || { WERR="目录 $1 已不是核实过的那个目录"; return 1; }
  pin_root || return 1
  return 0
}

ctr_state(){
  c="${1%/}"
  [ -d "$c/rootfs/etc" ] && { echo dir; return; }
  [ -f "$c/rootfs.img" ] && { echo img; return; }
  [ -d "$c/rootfs" ] && { echo broken; return; }
  echo unknown
}

# 前提：调用处已跑过 ctr_root "$1"，CTR_ERR 里是具体原因
why_no_root(){  # $1=容器目录 -> 一句人话
  [ -n "$CTR_ERR" ] && { echo "$CTR_ERR"; return; }
  case "$(ctr_state "$1")" in
    img)    echo "容器未运行，rootfs.img 没 loop 挂载（启动容器后再试）" ;;
    broken) echo "rootfs 目录下没有 etc，可能是创建失败的残留" ;;
    unknown) echo "目录里既没有 rootfs/ 也没有 rootfs.img" ;;
    *)      echo "rootfs 不可用" ;;
  esac
}

# 符合 ONLY 过滤的容器目录（不管 rootfs 能不能用）
matching(){
  for d in "$BASE"/*/; do
    [ -d "$d" ] || continue
    c="${d%/}"
    [ -n "$ONLY" ] && [ "$(basename "$c")" != "$ONLY" ] && continue
    printf '%s\n' "$c"
  done
}

# 调用处别写 for c in $(containers)：未加引号的展开会按空格切碎带空格的容器名。
containers(){
  for d in "$BASE"/*/; do
    [ -d "$d" ] || continue
    c="${d%/}"; n=$(basename "$c")
    [ -n "$ONLY" ] && [ "$n" != "$ONLY" ] && continue
    ctr_root "$c"
    [ -n "$CTR_ROOT" ] && printf '%s\n' "$c"
  done
}

probe(){  # $1=url -> 秒数(失败 99)
  t=$(curl -o /dev/null -s -m 4 -w "%{time_total}" "$1" 2>/dev/null)
  [ -z "$t" ] && t=99
  echo "$t"
}

pick_best(){  # $1=codename $2=distro -> 输出站名(不依赖临时文件)
  best=""; bt=99
  for m in ustc tuna ali huawei; do
    if [ "$2" = "debian" ]; then u="$(deb_of "$m")/dists/$1/Release"
    else u="$(ubu_of "$m")/dists/$1/Release"; fi
    t=$(probe "$u")
    echo "   测速 $m: ${t}s" >&2
    if [ "$(awk -v a="$t" -v b="$bt" 'BEGIN{print (a<b)?1:0}' 2>/dev/null)" = "1" ]; then
      bt="$t"; best="$m"
    fi
  done
  [ -z "$best" ] && best=ustc
  echo "$best"
}

# ---------- 原子写入 ----------
WERR=""
TMPW=""
TMPX=dsm-tmp
ROOT_PIN=""

# 备份写进唯一暂存名，校验后用硬链接发布到 .bak：目标已存在即失败，既不覆盖也不会露出半截备份。
# $2=link 只给 resolv.conf 用：允许保留上一轮自己生成的 .bak 软链接，不跟随。
ensure_backup(){  # $1=file $2=link(可选)
  f="$1"
  guard_dir "$(dirname "$f")" || return 1
  if [ -L "$f.bak" ]; then
    if [ "$2" = link ]; then return 0; fi
    WERR="备份位置被软链接占用: $f.bak"; return 1
  fi
  if [ -e "$f.bak" ]; then
    [ -f "$f.bak" ] || { WERR="备份不是普通文件: $f.bak"; return 1; }
    return 0
  fi
  if [ -L "$f" ]; then
    [ "$2" = link ] || { WERR="目标是软链接，拒绝备份: $f"; return 1; }
    ln -sT -- "$(readlink "$f")" "$f.bak" 2>/dev/null || { WERR="备份软链接失败: $f"; return 1; }
    [ -L "$f.bak" ] || { WERR="备份未生成: $f.bak"; return 1; }
    return 0
  fi
  [ -e "$f" ] || return 0
  d=$(dirname "$f"); b=$(basename "$f")
  bs=$(mktemp "$d/$b.bak.$TMPX.XXXXXX" 2>/dev/null) \
    || { WERR="无法创建备份临时文件: $f"; return 1; }
  if ! cp -p "$f" "$bs" 2>/dev/null || ! cmp -s "$f" "$bs"; then
    WERR="备份失败: $f"; rm -f "$bs"; return 1
  fi
  # 硬链接发布同一个 inode：目标已存在就失败，绝不覆盖，任何时刻 .bak 都不是半截文件
  if ! ln -T -- "$bs" "$f.bak" 2>/dev/null; then
    WERR="备份发布失败，$f.bak 已存在"; rm -f "$bs"; return 1
  fi
  rm -f "$bs"
  [ -f "$f.bak" ] || { WERR="备份未生成: $f.bak"; return 1; }
  cmp -s "$f" "$f.bak" || { WERR="备份与原文件不一致: $f.bak"; return 1; }
  return 0
}

w_tmp(){  # $1=file $2=link(可选) -> 同目录唯一临时文件 TMPW，保留原文件属主/权限
  d=$(dirname "$1"); b=$(basename "$1")
  [ -L "$1" ] && [ "$2" != link ] && { WERR="目标是软链接，拒绝跟随: $1"; return 1; }
  [ -e "$1" ] && [ ! -f "$1" ] && [ ! -L "$1" ] && { WERR="目标不是普通文件: $1"; return 1; }
  guard_dir "$d" || return 1
  TMPW=$(mktemp "$d/$b.$TMPX.XXXXXX" 2>/dev/null) || { WERR="无法创建临时文件: $1"; return 1; }
  if [ ! -L "$1" ] && [ -f "$1" ]; then
    cp -p "$1" "$TMPW" 2>/dev/null || { WERR="无法复制原文件: $1"; w_drop; return 1; }
  else
    chmod 644 "$TMPW" 2>/dev/null || true
  fi
  return 0
}

w_drop(){  # 只清理本次自己建的临时文件
  [ -n "$TMPW" ] && rm -f "$TMPW"
  TMPW=""
}

w_commit(){  # $1=file
  mv -fT -- "$TMPW" "$1" 2>/dev/null || { WERR="写入失败: $1"; w_drop; return 1; }
  TMPW=""
  return 0
}

# $1=in $2=out-tmp $3=distro $4=main $5=sec ; stdout = 命中的官方源条数
apt_rewrite(){
  awk -v distro="$3" -v main="$4" -v sec="$5" -v ofile="$2" '
function strip(u,  o) {
  o = u
  if (o !~ /^[A-Za-z][A-Za-z0-9+.-]*:\/\//) return ""
  sub(/^[A-Za-z][A-Za-z0-9+.-]*:\/\//, "", o)
  return o
}
function host(u,  o) {
  o = strip(u); if (o == "") return ""
  if (index(o, "/") > 0) return tolower(substr(o, 1, index(o, "/") - 1))
  return tolower(o)
}
function seg(u,  o) {
  o = strip(u); if (o == "" || index(o, "/") == 0) return ""
  o = substr(o, index(o, "/") + 1)
  if (index(o, "/") > 0) o = substr(o, 1, index(o, "/") - 1)
  return tolower(o)
}
function ours_host(h, distro) {
  if (distro == "ubuntu") {
    if (h == "ubuntu.com" || h ~ /(^|\.)ubuntu\.com$/) return 1
  } else if (distro == "debian") {
    if (h == "debian.org" || h ~ /(^|\.)debian\.(org|net)$/) return 1
  } else return 0
  return (h == "mirrors.ustc.edu.cn" || h == "mirrors.tuna.tsinghua.edu.cn" \
          || h == "mirrors.aliyun.com" || h == "repo.huaweicloud.com") ? 1 : 0
}
# 先看路径再看域名：security 仓的域名和主仓同源，只按域名会分错
function kind(u,  h, s) {
  h = host(u); if (h == "") return ""
  if (!ours_host(h, distro)) return ""
  s = seg(u)
  if (distro == "ubuntu") {
    if (s == "" ) return (h == "security.ubuntu.com") ? "sec" : "main"
    if (s == "ubuntu-ports") return "main"
    if (s != "ubuntu") return ""
    return (h == "security.ubuntu.com") ? "sec" : "main"
  }
  if (distro == "debian") {
    if (s == "debian-security") return "sec"
    if (s == "debian" || s == "") return "main"
    return ""
  }
  return ""
}
function mapuri(u,  k) { k = kind(u); if (k == "") return ""; return (k == "sec" ? sec : main) "/" }
{
  line = $0
  if (line ~ /^[ \t]*URIs:[ \t]/) {
    match(line, /^[ \t]*URIs:[ \t]+/)
    head = substr(line, 1, RLENGTH)
    rest = substr(line, RLENGTH + 1)
    nn = split(rest, tk, /[ \t]+/)
    join = ""; chg = 0
    for (i = 1; i <= nn; i++) {
      if (tk[i] == "") continue
      nu = mapuri(tk[i])
      if (nu != "") { found++; if (tk[i] != nu) chg = 1; tk[i] = nu }
      join = (join == "" ? tk[i] : join " " tk[i])
    }
    if (chg) print (head join) > ofile
    else print line > ofile
    next
  }
  if (line ~ /^[ \t]*#/ || line ~ /^[ \t]*$/) { print line > ofile; next }
  if (match(line, /^[ \t]*deb(-src|-udeb)?[ \t]+/)) {
    head = substr(line, 1, RLENGTH)
    rest = substr(line, RLENGTH + 1)
    if (substr(rest, 1, 1) == "[") {
      p = index(rest, "]")
      if (p == 0) { print line > ofile; next }
      head = head substr(rest, 1, p)
      rest = substr(rest, p + 1)
      if (match(rest, /^[ \t]+/)) { head = head substr(rest, 1, RLENGTH); rest = substr(rest, RLENGTH + 1) }
    }
    uri = rest
    if (match(rest, /[ \t]/)) uri = substr(rest, 1, RSTART - 1)
    nu = mapuri(uri)
    if (nu == "") { print line > ofile; next }
    found++
    if (uri != nu) print (head nu substr(rest, length(uri) + 1)) > ofile
    else print line > ofile
    next
  }
  print line > ofile
}
END { printf "%d", found + 0 }' "$1"
}

# 改写一个源文件里的官方源条目；RW_FOUND=命中数, RW_WRITE=是否落盘
rewrite_file(){  # $1=file $2=distro $3=main $4=sec
  RW_FOUND=0; RW_WRITE=0
  [ -f "$1" ] || return 0
  w_tmp "$1" || return 1
  n=$(apt_rewrite "$1" "$TMPW" "$2" "$3" "$4" 2>/dev/null) || { WERR="解析失败: $1"; rm -f "$TMPW"; TMPW=""; return 1; }
  case "$n" in ''|*[!0-9]*) WERR="解析失败: $1"; rm -f "$TMPW"; TMPW=""; return 1 ;; esac
  RW_FOUND="$n"
  [ "$RW_FOUND" = 0 ] && { rm -f "$TMPW"; TMPW=""; return 0; }
  cmp -s "$1" "$TMPW" && { rm -f "$TMPW"; TMPW=""; return 0; }
  ensure_backup "$1" || { rm -f "$TMPW"; TMPW=""; return 1; }
  w_commit "$1" || return 1
  RW_WRITE=1
  return 0
}

# 没有任何官方源条目时，补一段标准源。APT_* 由调用处设置
append_official(){  # $1=file
  w_tmp "$1" || return 1
  if [ -n "$APT_DEB822" ]; then
    {
      [ -s "$1" ] && echo ""
      echo "Types: deb"
      echo "URIs: $APT_MAIN/"
      echo "Suites: $APT_COD $APT_COD-updates $APT_COD-backports"
      echo "Components: $APT_COMPS"
      echo "Signed-By: $APT_KEYRING"
      echo ""
      echo "Types: deb"
      echo "URIs: $APT_SEC/"
      echo "Suites: $APT_COD-security"
      echo "Components: $APT_COMPS"
      echo "Signed-By: $APT_KEYRING"
    } >>"$TMPW" 2>/dev/null || { WERR="写入失败: $TMPW"; rm -f "$TMPW"; TMPW=""; return 1; }
  else
    {
      [ -s "$1" ] && echo ""
      echo "deb $APT_MAIN/ $APT_COD $APT_COMPS"
      echo "deb $APT_MAIN/ $APT_COD-updates $APT_COMPS"
      echo "deb $APT_MAIN/ $APT_COD-backports $APT_COMPS"
      echo "deb $APT_SEC/ $APT_COD-security $APT_COMPS"
    } >>"$TMPW" 2>/dev/null || { WERR="写入失败: $TMPW"; rm -f "$TMPW"; TMPW=""; return 1; }
  fi
  ensure_backup "$1" || { rm -f "$TMPW"; TMPW=""; return 1; }
  w_commit "$1" || return 1
  return 0
}

# 并存时只删能证明与 deb822 完全等价的官方 binary 行；deb-src/带选项/不同组件/第三方一律保留，判不了只提示。
dedupe_official(){  # $1=list $2=sources $3=main $4=sec $5=keyring
  [ -f "$1" ] && [ -f "$2" ] || return 0
  w_tmp "$1" || return 1
  res=$(awk -v sf="$2" -v main="$3" -v sec="$4" -v keyring="$5" -v ofile="$TMPW" '
function trim(s) { gsub(/^[ \t]+|[ \t]+$/, "", s); return s }
function base(u) { u = trim(u); sub(/\/+$/, "", u); return u }
function ours(u,  t) {
  t = base(u); if (t == "") return ""
  if (t == base(sec)) return "sec"
  if (t == base(main)) return "main"
  return ""
}
function flush(  i, ss, n2) {
  if (ukind != "" && suites != "" && intyp ~ /(^|[ \t])deb([ \t]|$)/) {
    n2 = split(suites, ss, /[ \t]+/)
    if (bad || ucount != 1 || intyp != "deb") {
      for (i = 1; i <= n2; i++) if (ss[i] != "") suspect[ss[i]] = 1
    } else {
      for (i = 1; i <= n2; i++) if (ss[i] != "") have[ss[i] "|" comps "|" ukind] = 1
    }
  }
  intyp = ""; ucount = 0; ukind = ""; suites = ""; comps = ""; bad = 0
}
FILENAME == sf {
  if ($0 ~ /^[ \t]*$/) { flush(); next }
  if ($0 ~ /^[ \t]*#/) { next }
  if ($0 !~ /^[ \t]*[A-Za-z][A-Za-z0-9-]*:/) { bad = 1; next }
  f = trim($0); nm = tolower(substr(f, 1, index(f, ":") - 1)); vv = trim(substr(f, index(f, ":") + 1))
  if (nm == "types") { intyp = tolower(vv); if (intyp != "deb") bad = 1 }
  else if (nm == "uris") {
    ucount = 0; ukind = ""; nt = split(vv, ur, /[ \t]+/)
    for (i = 1; i <= nt; i++) {
      if (ur[i] == "") continue
      k = ours(ur[i])
      if (k == "") bad = 1; else { ucount++; ukind = k }
    }
  }
  else if (nm == "suites") suites = vv
  else if (nm == "components") comps = vv
  else if (nm == "signed-by") { if (vv != trim(keyring)) bad = 1 }
  else bad = 1
  next
}
FNR == 1 { flush() }
{
  line = $0
  if (!match(line, /^[ \t]*deb[ \t]+/)) { print line > ofile; next }
  rest = substr(line, RSTART + RLENGTH)
  opts = 0
  if (substr(rest, 1, 1) == "[") {
    p = index(rest, "]")
    if (p == 0) { print line > ofile; next }
    rest = substr(rest, p + 1); opts = 1
  }
  nf = split(rest, tk, /[ \t]+/); uri = ""; suite = ""; cp = ""; no = 0
  for (i = 1; i <= nf; i++) {
    if (tk[i] == "") continue
    no = no + 1
    if (no == 1) uri = tk[i]
    else if (no == 2) suite = tk[i]
    else cp = (cp == "" ? tk[i] : cp " " tk[i])
  }
  k = ours(uri)
  if (k == "") { print line > ofile; next }
  if (!opts && (suite "|" cp "|" k in have)) { dropped++; next }
  if (suite in suspect) maybe++
  print line > ofile
}
END { printf "%d %d", dropped + 0, maybe + 0 }' "$2" "$1") \
    || { WERR="比对失败: $1"; w_drop; return 1; }
  dropped=${res%% *}; maybe=${res##* }
  case "$dropped" in ''|*[!0-9]*) w_drop; return 0 ;; esac
  [ "$maybe" != 0 ] && echo "   提示: 疑似重复官方源但无法证明等价，已保留"
  [ "$dropped" = 0 ] && { w_drop; return 0; }
  cmp -s "$1" "$TMPW" && { w_drop; return 0; }
  ensure_backup "$1" || { w_drop; return 1; }
  w_commit "$1" || return 1
  echo "   已去掉 $dropped 条与 $(basename "$2") 重复的官方源行"
  return 0
}

# 只换 index-url / trusted-host，pip.conf 其余段落和键保留
write_pip_conf(){  # $1=file $2=index-url $3=host
  w_tmp "$1" || return 1
  in_f="$1"; [ -f "$1" ] || in_f=/dev/null
  awk -v idx="$2" -v hst="$3" -v ofile="$TMPW" '
{ a[NR] = $0 }
END {
  n = NR; g = 0
  for (i = 1; i <= n; i++) if (tolower(a[i]) ~ /^[ \t]*\[global\]/) { g = i; break }
  if (g == 0) {
    for (i = 1; i <= n; i++) print a[i] > ofile
    if (n) print "" > ofile
    print "[global]" > ofile
    print "index-url = " idx > ofile
    print "trusted-host = " hst > ofile
    exit
  }
  e = n + 1
  for (i = g + 1; i <= n; i++) if (tolower(a[i]) ~ /^[ \t]*\[/) { e = i; break }
  fi = 0; fh = 0
  for (i = g + 1; i < e; i++) {
    li = tolower(a[i])
    if (!fi && li ~ /^[ \t]*index-url[ \t]*=/)    { a[i] = "index-url = " idx; fi = 1; continue }
    if (!fh && li ~ /^[ \t]*trusted-host[ \t]*=/) { a[i] = "trusted-host = " hst; fh = 1 }
  }
  for (i = 1; i <= g; i++) print a[i] > ofile
  if (!fi) print "index-url = " idx > ofile
  if (!fh) print "trusted-host = " hst > ofile
  for (i = g + 1; i <= n; i++) print a[i] > ofile
}' "$in_f" || { WERR="解析失败: $1"; rm -f "$TMPW"; TMPW=""; return 1; }
  ensure_backup "$1" || { rm -f "$TMPW"; TMPW=""; return 1; }
  w_commit "$1" || return 1
  return 0
}

# 只换 registry=，.npmrc 其余键保留
write_npmrc(){  # $1=file $2=registry
  w_tmp "$1" || return 1
  in_f="$1"; [ -f "$1" ] || in_f=/dev/null
  awk -v reg="$2" -v ofile="$TMPW" '
{ a[NR] = $0; n = NR }
END {
  f = 0
  for (i = 1; i <= n; i++) {
    if (a[i] ~ /^[ \t]*registry[ \t]*=/) { a[i] = "registry=" reg; f = 1 }
    print a[i] > ofile
  }
  if (!f) print "registry=" reg > ofile
}' "$in_f" || { WERR="解析失败: $1"; rm -f "$TMPW"; TMPW=""; return 1; }
  ensure_backup "$1" || { rm -f "$TMPW"; TMPW=""; return 1; }
  w_commit "$1" || return 1
  return 0
}

src_of(){  # $1=rootfs 根 -> 打印源文件内容
  R="$1"; A="$R/etc/apt"; found=0
  for f in "$A/sources.list" "$A/sources.list.d/ubuntu.sources" "$A/sources.list.d/debian.sources"; do
    [ -s "$f" ] || continue
    found=1
    echo "== $f =="
    cat "$f"
  done
  [ "$found" = 0 ] && { echo "（没找到 sources.list / *.sources，容器可能尚未初始化）"; return 1; }
  return 0
}

do_list(){
  n=0; m=0
  for d in "$BASE"/*/; do
    [ -d "$d" ] || continue
    c="${d%/}"; nm0=$(basename "$c")
    [ -n "$ONLY" ] && [ "$nm0" != "$ONLY" ] && continue
    n=$((n+1))
    ctr_root "$c"
    R="$CTR_ROOT"
    if [ -n "$R" ]; then
      nm=$(val PRETTY_NAME "$R/etc/os-release"); id=$(val ID "$R/etc/os-release")
      cod=$(val VERSION_CODENAME "$R/etc/os-release"); [ -z "$cod" ] && cod=$(val UBUNTU_CODENAME "$R/etc/os-release")
      s=$(grep -m1 -vE '^[[:space:]]*(#|$)' "$R/etc/apt/sources.list" 2>/dev/null)
      [ -z "$s" ] && s=$(sed -n 's/^URIs:[[:space:]]*//p' \
              "$R/etc/apt/sources.list.d/ubuntu.sources" \
              "$R/etc/apt/sources.list.d/debian.sources" 2>/dev/null | head -1)
      echo "[$n] $nm0  ${nm:-unknown}  (${id:-?}/${cod:-?})"
      echo "    源: ${s:-（空或使用 deb822）}"
      echo "    根: $R"
    else
      case "$(ctr_state "$c")" in
        img)    m=$((m+1))
                echo "[$n] $nm0  镜像未挂载  (${CTR_ERR:-容器未运行，rootfs.img 没有 loop 挂载})"
                echo "    源: （镜像未挂载，先启动容器再操作）" ;;
        broken) echo "[$n] $nm0  rootfs 为空  (创建失败的残留目录)"
                echo "    源: （$c/rootfs 下没有 etc）" ;;
        *)      echo "[$n] $nm0  无法识别  (缺 rootfs/etc 也缺 rootfs.img)"
                echo "    源: （目录里既没有 rootfs/ 也没有 rootfs.img）" ;;
      esac
    fi
  done
  [ "$n" = 0 ] && echo "没找到容器: $BASE"
  echo "---"
  echo "容器总数: $n"
  [ "$m" -gt 0 ] && echo "未挂载: $m 个（容器未运行，镜像没 loop 挂载，改不了文件）"
  echo "镜像挂载点: $MPB"
  return 0
}

do_src(){
  nm="$1"
  [ -z "$nm" ] && nm="$ONLY"
  if [ -z "$nm" ]; then
    c=$(containers | head -1)
    [ -n "$c" ] && nm=$(basename "$c")
  fi
  [ -z "$nm" ] && { echo "用法: mirror.sh src <容器名>"; return 1; }
  safe_name "$nm" || { echo "非法容器名: $nm"; return 1; }
  c="$BASE/$nm"
  [ -d "$c" ] || { echo "没有这个容器: $nm（$c 不存在）"; return 1; }
  ctr_root "$c"
  R="$CTR_ROOT"
  if [ -z "$R" ]; then
    echo "$nm: 没找到可用的 rootfs —— $(why_no_root "$c")"
    return 1
  fi
  echo "# $nm  root=$R"
  src_of "$R"
  return $?
}

# 每容器的写入主体放进子 shell：cd 进核实过的 root 后 cwd 就是持有的目录引用，之后只用相对路径写；
# 路径被换名重建时 guard 的 inode 校验会拒绝，写不进替身目录。退出码 0 完成 / 1 失败 / 2 跳过。
mirror_one(){  # $1=容器目录 $2=容器目录名
  c="$1"; nm0="$2"
  ctr_root "$c"
  R="$CTR_ROOT"; IMG="$CTR_IMG"
  if [ -z "$R" ]; then
    echo "== $nm0 =="
    if [ "$CTR_REJ" = 1 ]; then
      echo "   失败: 拒绝写入 —— $(why_no_root "$c")"
      return 1
    fi
    echo "   跳过: $(why_no_root "$c")"
    return 2
  fi
  id=$(val ID "$R/etc/os-release"); cod=$(val VERSION_CODENAME "$R/etc/os-release")
  [ -z "$cod" ] && cod=$(val UBUNTU_CODENAME "$R/etc/os-release")
  nm=$(val PRETTY_NAME "$R/etc/os-release")
  echo "== $nm0 : ${nm:-unknown} =="
  if [ -z "$cod" ]; then echo "   跳过: 无法识别版本代号"; return 2; fi
  case "$id" in
    ubuntu) DS=etc/apt/sources.list.d/ubuntu.sources
            APT_MAIN="$UBU"; APT_SEC="$UBU"; APT_COD="$cod"
            APT_KEYRING="/usr/share/keyrings/ubuntu-archive-keyring.gpg"
            APT_COMPS="main restricted universe multiverse" ;;
    debian) DS=etc/apt/sources.list.d/debian.sources
            APT_MAIN="$DEB"; APT_SEC="$DEB-security"; APT_COD="$cod"
            APT_KEYRING="/usr/share/keyrings/debian-archive-keyring.gpg"
            APT_COMPS="main contrib non-free non-free-firmware" ;;
    *) echo "   跳过: 未支持的发行版 $id"; return 2 ;;
  esac
  (
    CTR_ROOT="$R"; CTR_IMG="$IMG"
    cd "$R" 2>/dev/null || { echo "   失败: 无法进入 $R"; exit 1; }
    ROOT_PIN=$(pwd -P) || ROOT_PIN=""
    [ -n "$ROOT_PIN" ] || { echo "   失败: 无法确定 $R 的位置"; exit 1; }
    [ "$R" -ef . ] || { echo "   失败: $R 已不是原来的目录，拒绝写入"; exit 1; }
    pin_root || { echo "   失败: ${WERR:-$R 的镜像身份已变化}"; exit 1; }
    S=etc/apt/sources.list
    found_total=0; c_err=0
    for f in "$S" "$DS"; do
      [ -e "$f" ] || continue
      if [ ! -f "$f" ]; then WERR="目标不是普通文件: $f"; c_err=1; break; fi
      rewrite_file "$f" "$id" "$APT_MAIN" "$APT_SEC" || { c_err=1; break; }
      found_total=$((found_total + RW_FOUND))
      if [ "$RW_WRITE" = 1 ]; then
        echo "   已写入 $(basename "$f") ($RW_FOUND 条官方源 -> $APT_MAIN)"
      elif [ "$RW_FOUND" != 0 ]; then
        echo "   已是目标源: $(basename "$f")"
      fi
    done
    if [ "$c_err" != 0 ]; then
      echo "   失败: ${WERR:-apt 源未能重写}"
      echo "   已停止该容器后续写入（pip/npm 未改动）"
      exit 1
    fi
    if [ "$found_total" = 0 ]; then
      # 两个文件里都没有该发行版的官方源条目，才补一段标准源
      APT_DEB822=""
      if [ -f "$DS" ]; then tgt="$DS"; APT_DEB822=1; else tgt="$S"; fi
      if ! append_official "$tgt"; then
        echo "   失败: ${WERR:-无法追加官方源}"
        exit 1
      fi
      echo "   已写入 $(basename "$tgt") ($APT_COD)"
    elif [ -f "$S" ] && [ -f "$DS" ]; then
      if ! dedupe_official "$S" "$DS" "$APT_MAIN" "$APT_SEC" "$APT_KEYRING"; then
        echo "   失败: ${WERR:-官方源去重未成功}"
        exit 1
      fi
    fi
    if ! write_pip_conf etc/pip.conf "$PY" "$(printf '%s' "$PY" | sed 's#https\?://##; s#/.*##')"; then
      echo "   失败: ${WERR:-pip 镜像未写入}"
      exit 1
    fi
    if [ -d root ] && ! write_npmrc root/.npmrc "https://registry.npmmirror.com"; then
      echo "   失败: ${WERR:-npm 镜像未写入}"
      exit 1
    fi
    echo "   已配置 pip / npm 镜像"
    exit 0
  )
}

do_mirror(){
  [ -n "$ONLY" ] && echo "（仅处理容器: $ONLY）"
  first=$(containers | head -1)
  if [ -z "$first" ] && [ -z "$(matching | head -1)" ]; then
    echo "没找到容器: $BASE"
    return 1
  fi
  c0=""; i0=""
  if [ -n "$first" ]; then
    ctr_root "$first"
    R0="$CTR_ROOT"
    c0=$(val VERSION_CODENAME "$R0/etc/os-release"); [ -z "$c0" ] && c0=$(val UBUNTU_CODENAME "$R0/etc/os-release")
    i0=$(val ID "$R0/etc/os-release")
  fi
  if [ "$MIR" = "auto" ] && [ -z "$c0" ]; then
    echo "没有可识别版本代号的容器，跳过测速"
    MIR=ustc
  fi
  if [ "$MIR" = "auto" ]; then
    echo "自动测速（$i0/$c0）…"
    MIR=$(pick_best "$c0" "$i0")
    echo "=> 选中: $MIR"
  fi

  UBU=$(ubu_of "$MIR"); DEB=$(deb_of "$MIR"); PY=$(py_of "$MIR")
  case "$i0" in
    debian) echo "apt : $DEB" ;;
    ubuntu) echo "apt : $UBU" ;;
    *)      echo "apt : $UBU （$i0 未识别，按 ubuntu 处理）" ;;
  esac
  echo "pip : $PY"
  echo "---"

  done_n=0; skip_n=0; fail_n=0
  for d in "$BASE"/*/; do
    [ -d "$d" ] || continue
    c="${d%/}"; nm0=$(basename "$c")
    [ -n "$ONLY" ] && [ "$nm0" != "$ONLY" ] && continue
    ( mirror_one "$c" "$nm0" )
    case $? in
      0) done_n=$((done_n+1)) ;;
      2) skip_n=$((skip_n+1)) ;;
      *) fail_n=$((fail_n+1)) ;;
    esac
  done
  echo "---"
  echo "小结: 完成 $done_n 跳过 $skip_n 失败 $fail_n"
  [ "$done_n" -gt 0 ] && echo "进容器执行: apt update"
  [ "$fail_n" != 0 ] && return 1
  [ -n "$ONLY" ] && [ "$done_n" = 0 ] && { echo "$ONLY: 没有完成换源"; return 1; }
  return 0
}

# 同 mirror_one：写入在子 shell 内以相对路径进行，cwd 持有已核实的 root 引用。
# 退出码 0 完成 / 1 失败 / 2 跳过。
dns_one(){  # $1=容器目录 $2=容器目录名
  c="$1"; nm0="$2"
  ctr_root "$c"
  R="$CTR_ROOT"; IMG="$CTR_IMG"
  if [ -z "$R" ]; then
    if [ "$CTR_REJ" = 1 ]; then
      echo "$nm0: 失败: 拒绝写入 —— $(why_no_root "$c")"
      return 1
    fi
    echo "$nm0: 跳过（$(why_no_root "$c")）"
    return 2
  fi
  (
    CTR_ROOT="$R"; CTR_IMG="$IMG"
    cd "$R" 2>/dev/null || { echo "$nm0: 失败: 无法进入 $R"; exit 1; }
    ROOT_PIN=$(pwd -P) || ROOT_PIN=""
    [ "$ROOT_PIN" = "$R" ] || { echo "$nm0: 失败: $R 已不是原来的目录，拒绝写入"; exit 1; }
    pin_root || { echo "$nm0: 失败: ${WERR:-$R 的镜像身份已变化}"; exit 1; }
    F=etc/resolv.conf
    D=etc/apt/apt.conf.d
    # 内容备进临时文件、原软链接留到备份后才被 mv 顶掉，中途失败不会把 resolv.conf 弄没
    w_tmp "$F" link || { echo "$nm0: 失败: ${WERR:-无法准备 $F}"; exit 1; }
    {
      echo "# set by droidspaces webui $(date '+%Y-%m-%d %H:%M')"
      echo "nameserver $D1"
      echo "nameserver $D2"
      echo "nameserver 8.8.8.8"
      echo "options timeout:2 attempts:2"
    } > "$TMPW" 2>/dev/null || { WERR="无法写入 $F"; w_drop; echo "$nm0: 失败: $WERR"; exit 1; }
    ensure_backup "$F" link || { WERR="${WERR:-备份 $F 失败}"; w_drop; echo "$nm0: 失败: $WERR"; exit 1; }
    w_commit "$F" || { echo "$nm0: 失败: ${WERR:-DNS 未写入}"; exit 1; }
    echo "$nm0: DNS -> $D1 $D2"
    G=etc/gai.conf
    if ! grep -q "precedence ::ffff:0:0/96" "$G" 2>/dev/null; then
      w_tmp "$G" || { echo "   失败: ${WERR:-无法准备 $G}"; exit 1; }
      printf 'precedence ::ffff:0:0/96  100\n' >> "$TMPW" 2>/dev/null \
        || { WERR="无法写入 $G"; w_drop; echo "   失败: $WERR"; exit 1; }
      ensure_backup "$G" || { WERR="${WERR:-备份 $G 失败}"; w_drop; echo "   失败: $WERR"; exit 1; }
      w_commit "$G" || { echo "   失败: ${WERR:-无法写入 $G}"; exit 1; }
    fi
    echo "   已设置 IPv4 优先 (gai.conf)"
    # 先验父目录再逐层建，mkdir 不会顺着软链接跑到外部
    d_err=0
    for lvl in etc etc/apt "$D"; do
      if [ -L "$lvl" ]; then
        WERR="$lvl 是软链接，拒绝在其下写入"; d_err=1; break
      fi
      [ -d "$lvl" ] && continue
      guard_dir "$(dirname "$lvl")" || { d_err=1; break; }
      mkdir "$lvl" 2>/dev/null || { WERR="无法创建 $lvl"; d_err=1; break; }
    done
    [ "$d_err" = 0 ] && guard_dir "$D" || { echo "   失败: ${WERR:-$D 不可用}"; exit 1; }
    K="$D/99fast"
    w_tmp "$K" || { echo "   失败: ${WERR:-无法准备 $K}"; exit 1; }
    {
      echo "// by droidspaces webui"
      echo 'Acquire::Languages "none";'
      echo 'Acquire::http::No-Cache "true";'
      echo 'Acquire::http::Pipeline-Depth "10";'
      echo 'Acquire::Queue-Mode "host";'
      echo 'Acquire::Retries "3";'
      echo 'Acquire::http::Timeout "15";'
    } > "$TMPW" 2>/dev/null || { WERR="无法写入 $K"; w_drop; echo "   失败: $WERR"; exit 1; }
    ensure_backup "$K" || { WERR="${WERR:-备份 $K 失败}"; w_drop; echo "   失败: $WERR"; exit 1; }
    w_commit "$K" || { echo "   失败: ${WERR:-无法写入 $K}"; exit 1; }
    echo "   已写入 apt 加速配置 (99fast)"
    exit 0
  )
}

do_dns(){
  [ -n "$ONLY" ] && echo "（仅处理容器: $ONLY）"
  done_n=0; skip_n=0; fail_n=0
  for d in "$BASE"/*/; do
    [ -d "$d" ] || continue
    c="${d%/}"; nm0=$(basename "$c")
    [ -n "$ONLY" ] && [ "$nm0" != "$ONLY" ] && continue
    ( dns_one "$c" "$nm0" )
    case $? in
      0) done_n=$((done_n+1)) ;;
      2) skip_n=$((skip_n+1)) ;;
      *) fail_n=$((fail_n+1)) ;;
    esac
  done
  echo "---"
  echo "小结: 完成 $done_n 跳过 $skip_n 失败 $fail_n"
  echo "提示: Droidspaces 启动会按容器配置重写 resolv.conf,"
  echo "      DNS 的正路是在 Droidspaces 里填 223.5.5.5,119.29.29.29"
  [ "$fail_n" != 0 ] && return 1
  return 0
}

case "$ACT" in
  list) do_list ;;
  src)  do_src "${3:-${2:-}}" ;;
  dns)  do_dns ;;
  all)
    do_mirror; rc_m=$?
    echo "---"
    do_dns; rc_d=$?
    if [ "$rc_m" != 0 ] || [ "$rc_d" != 0 ]; then
      echo "all: 换源 rc=$rc_m / DNS rc=$rc_d，存在失败项"
      exit 1
    fi
    ;;
  *)    do_mirror ;;
esac
