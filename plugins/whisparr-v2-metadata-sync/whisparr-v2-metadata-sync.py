import json
import os
import sys
from urllib.parse import urlparse

import requests
from stashapi import log
from stashapi.stashapp import StashInterface

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PLUGIN_ID = "whisparr-v2-metadata-sync"

REQUEST_TIMEOUT = 15

API_PREFIX = "/api/v3"
STATUS_ENDPOINT = f"{API_PREFIX}/system/status"

TPDB_STASHBOX_ENDPOINT = "https://theporndb.net/graphql"
TPDB_API_BASE = "https://api.theporndb.net"

STASHDB_STASHBOX_ENDPOINT = "https://stashdb.org/graphql"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def get_settings(stash):
    """
    Retrieve and validate plugin settings.
    Returns settings with the detected Whisparr version.
    """

    config = stash.get_configuration() or {}
    plugins = config.get("plugins") or {}
    settings = plugins.get(PLUGIN_ID) or {}

    return validate_settings(
        {
            "whisparrUrl": settings.get("whisparrUrl"),
            "whisparrApiKey": settings.get("whisparrApiKey"),
        }
    )


def validate_settings(settings):
    """
    Validate Whisparr configuration and detect application version.
    """

    url = (settings.get("whisparrUrl") or "").strip()
    api_key = (settings.get("whisparrApiKey") or "").strip()

    if not url:
        log.error("Whisparr URL is not set.")
        return None

    if not api_key:
        log.error("Whisparr API key is not set.")
        return None

    parsed_url = urlparse(url)

    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        log.error("Invalid Whisparr URL.")
        return None

    try:
        parsed_url.port
    except ValueError:
        log.error("Invalid Whisparr URL: invalid port.")
        return None

    if parsed_url.query or parsed_url.fragment:
        log.error("Whisparr URL must not contain query parameters or fragments.")
        return None

    url = url.rstrip("/")

    headers = {"X-Api-Key": api_key, "Accept": "application/json"}

    try:
        response = requests.get(
            f"{url}{STATUS_ENDPOINT}", headers=headers, timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()
        status = response.json()

    except requests.exceptions.Timeout:
        log.error("Whisparr connection timed out.")
        return None

    except requests.exceptions.ConnectionError:
        log.error("Could not connect to Whisparr.")
        return None

    except requests.exceptions.HTTPError as e:
        log.error(f"Whisparr returned an HTTP error: {e}")
        return None

    except requests.exceptions.RequestException as e:
        log.error(f"Whisparr request failed: {e}")
        return None

    except ValueError:
        log.error("Whisparr returned invalid JSON.")
        return None

    if not isinstance(status, dict):
        log.error("Whisparr returned an unexpected status response.")
        return None

    version = status.get("version", "")

    try:
        major_version = int(version.split(".")[0])
    except (ValueError, AttributeError, IndexError):
        log.error(f"Could not determine Whisparr version: {version}")
        return None

    if major_version not in (2, 3):
        log.error(f"Unsupported Whisparr version: {version}")
        return None

    log.info(f"Connected to Whisparr v{major_version} ({version}).")

    return {
        "whisparrUrl": url,
        "whisparrApiKey": api_key,
        "whisparrVersion": major_version,
    }


# ---------------------------------------------------------------------------
# Whisparr API
# ---------------------------------------------------------------------------


def whisparr_request(endpoint, method="GET", params=None, data=None, settings=None):
    """
    Send an authenticated request to Whisparr.
    Both application versions use the /api/v3/ route prefix.
    """

    if not settings:
        log.error("Whisparr settings are unavailable.")
        return None

    url = f"{settings['whisparrUrl']}{API_PREFIX}/{endpoint.lstrip('/')}"

    headers = {"X-Api-Key": settings["whisparrApiKey"], "Accept": "application/json"}

    try:
        response = requests.request(
            method=method,
            url=url,
            headers=headers,
            params=params,
            json=data,
            timeout=REQUEST_TIMEOUT,
        )

        response.raise_for_status()

        if response.status_code == 204 or not response.content:
            return None

        return response.json()

    except requests.exceptions.Timeout:
        log.error("Whisparr request timed out.")

    except requests.exceptions.ConnectionError:
        log.error("Could not connect to Whisparr.")

    except requests.exceptions.HTTPError as e:
        log.error(f"Whisparr HTTP error: {e}")

    except requests.exceptions.RequestException as e:
        log.error(f"Whisparr request failed: {e}")

    except ValueError:
        log.error("Whisparr returned invalid JSON.")

    return None


# ---------------------------------------------------------------------------
# Stash scene helpers
# ---------------------------------------------------------------------------


def get_scene(stash, scene_id):
    """
    Retrieve scene details from Stash.
    """

    try:
        scene = stash.find_scene(scene_id)

        if not scene:
            log.error(f"Scene with ID {scene_id} not found in Stash.")
            return None

        log.debug(f"Retrieved scene {scene_id} from Stash.")

        return scene

    except Exception as e:
        log.error(f"Failed to retrieve scene {scene_id}: {e}")
        return None


# ---------------------------------------------------------------------------
# TPDB API
# ---------------------------------------------------------------------------


def find_endpoint_api_key(data, target_endpoint):
    """
    Recursively search Stash configuration for a matching Stash-Box
    endpoint and return its API key.

    This avoids relying on one assumed configuration nesting level.
    """

    if isinstance(data, dict):
        endpoint_url = data.get("endpoint")

        if isinstance(endpoint_url, str) and endpoint_url.rstrip(
            "/"
        ) == target_endpoint.rstrip("/"):
            api_key = data.get("api_key")

            if api_key:
                return api_key

        for value in data.values():
            result = find_endpoint_api_key(value, target_endpoint)

            if result:
                return result

    elif isinstance(data, list):
        for item in data:
            result = find_endpoint_api_key(item, target_endpoint)

            if result:
                return result

    return None


def get_tpdb_api_key(stash):
    """
    Find the API key for the configured TPDB Stash-Box endpoint.
    Never log the key.
    """

    try:
        config = stash.get_configuration() or {}

        api_key = find_endpoint_api_key(config, TPDB_STASHBOX_ENDPOINT)

        if api_key:
            log.info("Found configured TPDB Stash-Box API key.")
            return api_key

        log.error("TPDB Stash-Box endpoint was not found, or it has no API key.")

        return None

    except Exception as exc:
        log.error(f"Could not read Stash-Box configuration: {exc}")
        return None


def get_tpdb_scene_uuid(numeric_scene_id, api_key):
    """
    Convert a numeric TPDB scene ID into its Stash-compatible UUID.
    """

    if not numeric_scene_id or not api_key:
        log.error("TPDB lookup requires a scene ID and API key.")
        return None

    url = f"{TPDB_API_BASE}/scenes/{numeric_scene_id}"

    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}

    try:
        response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)

        response.raise_for_status()

        result = response.json() or {}
        scene_data = result.get("data") or {}

        scene_uuid = scene_data.get("id")

        if not scene_uuid:
            log.error(f"TPDB returned no UUID for scene ID {numeric_scene_id}.")
            return None

        log.info(f"Resolved TPDB scene ID {numeric_scene_id} to its UUID.")

        return scene_uuid

    except requests.exceptions.RequestException as exc:
        log.error(f"TPDB scene lookup failed for ID {numeric_scene_id}: {exc}")

    except (ValueError, TypeError, AttributeError) as exc:
        log.error(f"Invalid TPDB response: {exc}")

    return None


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------


def normalise_path(path):
    """
    Normalise paths for comparison.
    """

    if not path:
        return None

    return os.path.normcase(os.path.normpath(path))


# ---------------------------------------------------------------------------
# Whisparr v2 metadata lookup
# ---------------------------------------------------------------------------


def get_v2_metadata_id(stash, file_path, settings):
    """
    Find the Whisparr v2 scene for a Stash file and return its TPDB UUID.

    Lookup process:
      1. Find the Whisparr series containing the file.
      2. Retrieve the series episodes.
      3. Match the episode file path.
      4. Extract the numeric TPDB scene ID.
      5. Resolve that ID to its TPDB UUID.
    """

    if not file_path:
        log.error("Cannot look up Whisparr metadata: scene has no file path.")
        return None

    stash_path = normalise_path(file_path)

    # Retrieve all Whisparr series.
    series_list = whisparr_request("/series", settings=settings)

    if not isinstance(series_list, list):
        log.error("Could not retrieve series from Whisparr.")
        return None

    matching_series = []

    # Find the series directory containing this file.
    for series in series_list:
        series_path = normalise_path(series.get("path"))

        if not series_path:
            continue

        try:
            if os.path.commonpath([stash_path, series_path]) == series_path:
                matching_series.append(series)

        except ValueError:
            continue

    if not matching_series:
        log.error(f"No Whisparr series matched file: {file_path}")
        return None

    # Choose the most specific matching series directory.
    matching_series.sort(
        key=lambda item: len(normalise_path(item.get("path")) or ""), reverse=True
    )

    series_id = matching_series[0].get("id")

    if not series_id:
        log.error("Matched Whisparr series has no ID.")
        return None

    # Retrieve episodes, including their file information.
    episodes = whisparr_request(
        "/episode",
        params={"seriesId": series_id, "includeEpisodeFile": "true"},
        settings=settings,
    )

    if not isinstance(episodes, list):
        log.error(f"Could not retrieve episodes for series {series_id}.")
        return None

    numeric_scene_id = None

    for episode in episodes:
        if not episode.get("hasFile"):
            continue

        episode_file = episode.get("episodeFile") or {}

        episode_path = normalise_path(episode_file.get("path"))

        if episode_path == stash_path:
            numeric_scene_id = episode.get("tvdbId")
            break

    if not numeric_scene_id:
        log.error(f"No matching Whisparr episode found for: {file_path}")
        return None

    log.info(f"Found Whisparr v2 TPDB scene ID: {numeric_scene_id}")

    # Resolve numeric TPDB ID to the UUID Stash requires.
    tpdb_api_key = get_tpdb_api_key(stash)

    if not tpdb_api_key:
        return None

    return get_tpdb_scene_uuid(numeric_scene_id, tpdb_api_key)


# ---------------------------------------------------------------------------
# Whisparr v3 metadata lookup
# ---------------------------------------------------------------------------


def get_v3_metadata_id(stash, file_path, settings):
    """
    Find the Whisparr v3 movie matching a Stash file and return
    its StashDB UUID.

    Lookup process:
      1. Retrieve all Whisparr movie files.
      2. Match the file path.
      3. Extract the movie ID.
      4. Retrieve the corresponding movie.
      5. Return its StashDB UUID.
    """

    if not file_path:
        log.error("Cannot look up Whisparr v3 metadata: scene has no file path.")
        return None

    stash_path = normalise_path(file_path)

    # Retrieve all Whisparr movie files.
    movie_files = whisparr_request("/moviefile", settings=settings)

    if not isinstance(movie_files, list):
        log.error("Could not retrieve movie files from Whisparr.")
        return None

    matching_file = None

    # Find the movie file matching the Stash filepath.
    for movie_file in movie_files:
        movie_path = normalise_path(movie_file.get("path"))

        if movie_path == stash_path:
            matching_file = movie_file
            break

    if not matching_file:
        log.error(f"No matching Whisparr v3 movie file found for: {file_path}")
        return None

    movie_id = matching_file.get("movieId")

    if not movie_id:
        log.error(f"Matched Whisparr movie file has no movieId: {file_path}")
        return None

    log.info(f"Found matching Whisparr v3 movie ID: {movie_id}")

    # Retrieve the movie details.
    movie = whisparr_request(f"/movie/{movie_id}", settings=settings)

    if not isinstance(movie, dict):
        log.error(f"Could not retrieve Whisparr movie {movie_id}.")
        return None

    stash_id = movie.get("stashId")

    if not stash_id:
        log.error(f"Whisparr movie {movie_id} has no StashDB stashId.")
        return None

    log.info(f"Found StashDB UUID for Whisparr movie {movie_id}.")

    return stash_id


# ---------------------------------------------------------------------------
# Stash metadata synchronisation
# ---------------------------------------------------------------------------


def sync_stash_metadata(metadata_id, stash_box_endpoint, scene_id, stash):
    """
    Apply a StashID to a scene, then queue Stash metadata identification.

    Returns the identification job ID, or None if an operation fails.
    """

    if not metadata_id or not stash_box_endpoint or scene_id is None:
        log.error("Cannot sync metadata: missing metadata ID, endpoint or scene ID.")
        return None

    try:
        log.info(f"Applying StashID to scene {scene_id}.")

        # Retrieve the scene's existing Stash IDs.
        scene_query = """
        query FindSceneStashIDs($id: ID!) {
            findScene(id: $id) {
                id
                stash_ids {
                    endpoint
                    stash_id
                }
            }
        }
        """

        scene_result = stash.call_GQL(scene_query, {"id": str(scene_id)})

        scene_data = (scene_result or {}).get("findScene")

        if not scene_data:
            log.error(f"Could not find Stash scene {scene_id}.")
            return None

        existing_stash_ids = scene_data.get("stash_ids") or []

        # Preserve IDs belonging to other endpoints.
        updated_stash_ids = [
            item
            for item in existing_stash_ids
            if item.get("endpoint", "").rstrip("/") != stash_box_endpoint.rstrip("/")
        ]

        # Add the new ID for the selected endpoint.
        updated_stash_ids.append(
            {"endpoint": stash_box_endpoint, "stash_id": str(metadata_id)}
        )

        # Update the scene.
        update_mutation = """
        mutation UpdateSceneStashIDs($input: SceneUpdateInput!) {
            sceneUpdate(input: $input) {
                id
            }
        }
        """

        update_result = stash.call_GQL(
            update_mutation,
            {"input": {"id": str(scene_id), "stash_ids": updated_stash_ids}},
        )

        updated_scene = (update_result or {}).get("sceneUpdate")

        if not updated_scene:
            log.error(f"Failed to apply StashID to scene {scene_id}.")
            return None

        log.info(f"Successfully applied StashID {metadata_id}.")

        # Queue Stash metadata identification.
        identify_mutation = """
        mutation IdentifyScene($input: IdentifyMetadataInput!) {
            metadataIdentify(input: $input)
        }
        """

        identify_result = stash.call_GQL(
            identify_mutation,
            {
                "input": {
                    "sources": [
                        {
                            "source": {"stash_box_endpoint": stash_box_endpoint},
                            "options": {
                                "fieldOptions": [
                                    {
                                        "field": "PERFORMERS",
                                        "strategy": "MERGE",
                                        "createMissing": True,
                                    },
                                    {
                                        "field": "STUDIO",
                                        "strategy": "MERGE",
                                        "createMissing": True,
                                    },
                                    {
                                        "field": "TAGS",
                                        "strategy": "IGNORE",
                                        "createMissing": False,
                                    },
                                ]
                            },
                        }
                    ],
                    "sceneIDs": [str(scene_id)],
                }
            },
        )

        job_id = (identify_result or {}).get("metadataIdentify")

        if not job_id:
            log.error(
                f"Stash did not return an identification job ID for scene {scene_id}."
            )
            return None

        log.info(f"Metadata identification queued successfully. Job ID: {job_id}")

        return job_id

    except Exception as e:
        log.error(f"Metadata sync failed for scene {scene_id}: {e}")
        return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    """
    Entrypoint to the Whisparr metadata sync plugin.
    """

    try:
        json_input = json.loads(sys.stdin.read())
    except (ValueError, TypeError) as e:
        log.error(f"Could not read plugin input: {e}")
        return

    if "server_connection" not in json_input:
        log.error("Plugin input is missing server_connection.")
        return

    stash = StashInterface(json_input["server_connection"])

    args = json_input.get("args") or {}
    hook_context = args.get("hookContext")

    if not hook_context:
        log.error("No hook context received.")
        return

    hook_type = hook_context.get("type")
    scene_id = hook_context.get("id")

    if not hook_type or scene_id is None:
        log.error("Hook context is missing its type or scene ID.")
        return

    log.info(f"Received hook {hook_type} for scene {scene_id}.")

    # This plugin currently handles scenes only.
    if not hook_type.lower().startswith("scene"):
        log.info(f"Ignoring unsupported hook type: {hook_type}")
        return

    settings = get_settings(stash)

    if not settings:
        log.error("Whisparr settings are invalid or missing. Exiting.")
        return

    version = settings["whisparrVersion"]

    log.info(f"Using Whisparr v{version}.")

    # Retrieve the Stash scene.
    scene = get_scene(stash, scene_id)

    if not scene:
        log.error(f"Scene {scene_id} could not be retrieved. Exiting.")
        return

    files = scene.get("files") or []

    if not files:
        log.error(f"No file information found for scene {scene_id}.")
        return

    file_path = files[0].get("path")

    if not file_path:
        log.error(f"No file path found for scene {scene_id}. Exiting.")
        return

    log.info(f"Scene filepath: {file_path}")

    # Determine the metadata source and retrieve its ID.
    metadata_id = None
    stash_box_endpoint = None

    if version == 2:
        stash_box_endpoint = TPDB_STASHBOX_ENDPOINT

        log.info("Performing Whisparr v2 metadata lookup.")

        metadata_id = get_v2_metadata_id(stash, file_path, settings)

    elif version == 3:
        stash_box_endpoint = STASHDB_STASHBOX_ENDPOINT

        log.info("Performing Whisparr v3 metadata lookup.")

        metadata_id = get_v3_metadata_id(stash, file_path, settings)

    if not metadata_id:
        log.warning("No metadata ID found. Skipping Stash metadata sync.")
        return

    log.info(f"Metadata ID found: {metadata_id}")
    log.info(f"Using Stash-Box endpoint: {stash_box_endpoint}")

    # Apply the StashID and queue metadata identification.
    job_id = sync_stash_metadata(metadata_id, stash_box_endpoint, scene_id, stash)

    if job_id:
        log.info(f"Successfully queued metadata sync. Job ID: {job_id}")
    else:
        log.error("Metadata sync could not be started.")


if __name__ == "__main__":
    main()
