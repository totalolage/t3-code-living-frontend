#!/bin/bash
# Checking T3 Code takes about 12 GB. Private repositories get hosted runners with 8 GB, which
# then stop responding partway through a build. Swap gives those builds the missing room.
set -euo pipefail
file=/mnt/frontend.swap
sudo fallocate -l 8G "$file"
sudo chmod 600 "$file"
sudo mkswap "$file" > /dev/null
sudo swapon "$file"
free -h
