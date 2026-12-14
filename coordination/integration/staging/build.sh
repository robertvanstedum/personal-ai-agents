#!/bin/bash
set -euo pipefail
cd /opt/minimoi-staging/operators/native43-host2-20261214
test "$(docker image inspect minimoi-hotfix/dev-scheduler:654f5e5d-partners -f '{{.Id}}')" = sha256:08ad8a7943b1fd78bd4f2f05e6770d797746d2645a46235cac3ffdc10fe5985e
test "$(docker image inspect minimoi-staging/foundation43-tests:1991fdba6fa1 -f '{{.Id}}')" = sha256:bfaced4a04970000dc6318ac112b068b9e87ac4c8578b6d9ebe1e3258382b3a7
echo 'f530663272b5fe12ae05b1ce2a65b6bdaccbb31d341ffad0d3eb49568100bb12  ../foundation43-1991fdba6fa1/base.tar' | sha256sum -c -
echo '1c5a6945b3b93256a2acb042429f712fe04c10170b0eeb90902c49025cecaf62  wheel/native_coordination-1.1.0rc1-py3-none-any.whl' | sha256sum -c -
if [ ! -d source ]; then
  mkdir source
  tar xf ../foundation43-1991fdba6fa1/base.tar -C source
  python3 check_files.py source before
  git -C source apply "$PWD/native-review.patch"
fi
python3 check_files.py source after
chmod -R a+rX source staging
printf '*\n!source/\n!wheel/\n!staging/\n' > .dockerignore
docker build --network none --pull=false -t minimoi-staging/native43:host2 -f staging/Dockerfile . >build.log 2>&1 || { tail -15 build.log; exit 1; }
docker run --network none --rm --memory=384m minimoi-staging/native43:host2 -c 'import native_coordination,apscheduler,pytest,psycopg2,gunicorn,core.native_review_wire;print("PASS dependencies")'
