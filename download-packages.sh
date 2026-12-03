#!/bin/bash

PACKAGES_FOLDER="${1:-updates}"
COMPRESSED_FILE="${2:-updates.tar.gz}"
CURR_FOLDER="$(pwd)"
PACKAGES_FILE="${CURR_FOLDER}/packages.list"
ERROR_LOG="${CURR_FOLDER}/download_error.list"

install_dependencies() {
    apt update
    DEBIAN_FRONTEND=noninteractive apt install -y \
        dpkg-dev \
        mawk \
        gzip \
        tar
}

generate_packages_list() {
    # List all installed packages
    dpkg-query -W -f='${Status} ${package}=${version}\n' | grep "^install ok installed" | awk '{print $4}' >"${PACKAGES_FILE}"
    cat "${PACKAGES_FILE}"
}

download_package() {
    package="${1}"

    package_name=$(echo "${package}" | cut -d '=' -f 1)
    package_version=$(echo "${package}" | cut -d '=' -f 2)

    # Handle already downloaded packages
    downloaded_file=$(find . -name "${package_name}_*.deb")
    if [ -f "${downloaded_file}" ]; then
        # TODO: this verification won't work with files that have encoded some characters in the name
        # eg: version is '1:5.8.1+dfsg-2' but filename has '1%3a5.8.1+dfsg-2'
        downloaded_file_has_correct_version=$(echo "${downloaded_file}" | grep "${package_version}" || true)
        if [ -n "${downloaded_file_has_correct_version}" ]; then
            echo "Package ${package_name} already downloaded with version ${package_version}: ${downloaded_file}. Skipping..."
            return
        else
            echo "Older version for package ${package_name} found: ${downloaded_file}. Removing..."
            rm -f "${downloaded_file}"
        fi
    fi

    echo "Downloading ${package}..."
    if apt-get download "${package}" &>/dev/null; then
        return
    fi
    echo "Failed to download package ${package}. Retrying ..."

    # After a few attempts, take the latest version instead
    local i target
    for i in {1..10}; do
        sleep 1
        target="${package}"
        [ "${i}" -ge 7 ] && target="${package_name}"
        if apt-get download "${target}" &>/dev/null; then
            echo "Downloading ${target}, retry ${i}: success!"
            return
        fi
        echo "Downloading ${target}, retry ${i}: failed"
    done

    echo "Failed to download package ${package_name}. Skipping..."
    echo "${package}" >>"${ERROR_LOG}"
}

download_packages() {
    cd "${PACKAGES_FOLDER}"

    # One apt call for everything: each apt start is slow under emulation.
    # apt names every version it can't find and downloads nothing, so drop
    # those and retry; they go through download_package one at a time.
    local batch=() fallback=() gone=() output attempt
    mapfile -t batch <"${PACKAGES_FILE}"
    for attempt in 1 2 3 4 5; do
        [ ${#batch[@]} -eq 0 ] && break
        if output=$(apt-get download "${batch[@]}" 2>&1); then
            batch=()
            break
        fi
        mapfile -t gone < <(
            sed -nE "s/^E: Version '([^']+)' for '([^']+)' was not found$/\2=\1/p" <<<"${output}"
            sed -nE "s/^E: Can't find a source to download version '([^']+)' of '([^':]+)(:[^']+)?'$/\2=\1/p" <<<"${output}"
            sed -nE "s/^E: Unable to locate package ([^ ]+)$/\1=/p" <<<"${output}"
        )
        if [ ${#gone[@]} -eq 0 ]; then
            echo "Batch download failed (attempt ${attempt}):"
            tail -5 <<<"${output}"
            sleep 5
            continue
        fi
        echo "Not in any repository at that version: ${gone[*]}"
        local remaining=() package entry skip
        for package in "${batch[@]}"; do
            skip=
            for entry in "${gone[@]}"; do
                if [ "${package}" = "${entry}" ] || [ "${package%%=*}=" = "${entry}" ]; then
                    skip=1
                    fallback+=("${package}")
                    break
                fi
            done
            [ -z "${skip}" ] && remaining+=("${package}")
        done
        batch=("${remaining[@]}")
    done
    # Batch still failing: fetch what's left one at a time
    fallback+=("${batch[@]}")

    for package in "${fallback[@]}"; do
        download_package "${package}" &
        # Limit number of parallel downloads to 4
        while [ $(jobs | wc -l) -ge 4 ]; do
            sleep 0.5
        done
    done
    wait
    cd "${CURR_FOLDER}"
}

generate_packages_apt_file() {
    cd "${PACKAGES_FOLDER}"
    rm -rf Packages Release Packages.gz
    apt-ftparchive packages . > Packages
    apt-ftparchive \
        -o APT::FTPArchive::Release::Origin="pi-top-offline" \
        -o APT::FTPArchive::Release::Label="pi-top Offline Repository" \
        -o APT::FTPArchive::Release::Suite="offline" \
        -o APT::FTPArchive::Release::Architectures="armhf arm64 amd64 all" \
        -o APT::FTPArchive::Release::Components="main" \
        -o APT::FTPArchive::Release::Description="pi-top offline repository" \
        release . > Release

    # Change Release file date to the past to avoid errors on devices
    # where date is not synchronized
    sed -i "s|Date: .*|Date: $(date -R -u -d '2000-01-01')|g" Release
}

compress_folder() {
    cd "${CURR_FOLDER}"
    rm -rf "${COMPRESSED_FILE}"
    tar -czvf "${COMPRESSED_FILE}" "${PACKAGES_FOLDER}"
}

print_error_log() {
    if [ -f "${ERROR_LOG}" ]; then
        echo "Failed to download the following packages:"
        cat "${ERROR_LOG}"
    else
        echo "All packages downloaded successfully!"
    fi
}

main() {
    mkdir -p "${PACKAGES_FOLDER}"
    install_dependencies
    generate_packages_list
    download_packages
    generate_packages_apt_file
    compress_folder
    print_error_log
}

main
