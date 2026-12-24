#!/bin/bash
# Checking T3 Code takes about 12 GB. Private repositories get hosted runners with 8 GB, which
# then stop responding partway through a build. Swap gives those builds the missing room.
# Their disk is small too, and swap would fill it. The Android SDK and CodeQL that the runner
# image brings take more room than the swap, and no build uses them.
set -euo pipefail
file=/mnt/frontend.swap
sudo rm -rf /usr/local/lib/android /opt/hostedtoolcache/CodeQL
sudo fallocate -l 8G "$file"
sudo chmod 600 "$file"
sudo mkswap "$file" > /dev/null
sudo swapon "$file"
free -h
df -h / /mnt
