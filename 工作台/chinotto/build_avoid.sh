#!/bin/sh
# 編譯水電求解需要的 libavoid（Adaptagrams，LGPL-2.1，不隨本專案散布）。需要 git 和 C++ 編譯器（macOS：xcode-select --install）。
set -e
cd "$(dirname "$0")"
[ -d adaptagrams ] || git clone --depth 1 https://github.com/mjwybrow/adaptagrams.git
c++ -std=c++17 -O2 -shared -fPIC -I adaptagrams/cola avoid_capi.cpp adaptagrams/cola/libavoid/*.cpp -o libchinotto_avoid.dylib
echo "完成：$(pwd)/libchinotto_avoid.dylib"
