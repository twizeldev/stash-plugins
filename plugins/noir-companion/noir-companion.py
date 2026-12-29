import json
import sys
from urllib.parse import urlparse

import requests
from stashapi import log
from stashapi.stashapp import StashInterface

NOIR_PLUGIN_ID = "noir-companion"
NOIR_API_ENDPOINT = "/api/v1/stash"
REQUEST_TIMEOUT = 15


def get_settings(stash):
    config = stash.get_configuration() or {}
    plugins = config.get("plugins") or {}

    settings = plugins.get(NOIR_PLUGIN_ID) or {}

    return {
        "noirUrl": settings.get("noirUrl", "").strip(),
        "noirApiKey": settings.get("noirApiKey", "").strip(),
    }


def validate_noir_url(noir_url):
    noir_url = noir_url.strip()
    parsed_url = urlparse(noir_url)

    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        log.error("Invalid Noir URL.")
        return None

    try:
        parsed_url.port
    except ValueError:
        log.error("Invalid port in Noir URL.")
        return None

    return noir_url.rstrip("/") + NOIR_API_ENDPOINT


def get_entity(stash, entity_type, entity_id):
    entity_lookup = {
        "Scene": stash.find_scene,
        "Tag": stash.find_tag,
        "Performer": stash.find_performer,
        "Studio": stash.find_studio,
    }

    lookup_function = entity_lookup.get(entity_type)

    if not lookup_function:
        log.error("Unsupported entity type: %s" % entity_type)
        return None

    entity = lookup_function(entity_id)

    if not entity:
        log.error("Could not retrieve %s with ID %s" % (entity_type, entity_id))
        return None

    return entity


def remove_image_data(data):
    """
    Recursively remove image-related fields from an entity.
    """

    excluded_fields = {
        "image",
        "images",
        "image_path",
        "image_url",
        "image_blob",
        "image_data",
        "base64",
        "paths",
    }

    if isinstance(data, dict):
        cleaned_data = {}

        for key, value in data.items():
            if key.lower() in excluded_fields:
                continue

            if "base64" in key.lower():
                continue

            cleaned_data[key] = remove_image_data(value)

        return cleaned_data

    if isinstance(data, list):
        return [remove_image_data(item) for item in data]

    return data


def send_entity_to_noir(
    noir_url, noir_api_key, hook_type, entity_type, entity_id, entity_data
):
    endpoint_url = validate_noir_url(noir_url)

    if not endpoint_url:
        return False

    payload = {
        "event": hook_type,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "data": remove_image_data(entity_data),
    }

    headers = {
        "Authorization": "Bearer " + noir_api_key,
        "Content-Type": "application/json",
    }

    log.debug("Sending %s entity %s to Noir." % (entity_type, entity_id))

    try:
        response = requests.post(
            endpoint_url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT
        )

        log.debug("Noir returned HTTP %s." % response.status_code)

        if not 200 <= response.status_code < 300:
            log.error(
                "Noir rejected the %s entity (HTTP %s)."
                % (entity_type, response.status_code)
            )
            log.debug("Noir response: %s" % response.text)
            return False

        try:
            response_data = response.json()
        except ValueError:
            log.error("Noir returned invalid JSON.")
            return False

        if response_data.get("success") is not True:
            log.error("Noir reported an unsuccessful response.")
            log.debug(
                "Noir response message: %s"
                % response_data.get("message", "No message provided")
            )
            return False

        log.info("Successfully sent %s entity %s to Noir." % (entity_type, entity_id))

        log.debug(
            "Noir response message: %s"
            % response_data.get("message", "No message provided")
        )

        return True

    except requests.exceptions.Timeout:
        log.error("Request to Noir timed out.")

    except requests.exceptions.ConnectionError:
        log.error("Could not connect to Noir.")

    except requests.exceptions.RequestException as error:
        log.error("Noir request failed: %s" % error)

    return False


def main():
    try:
        json_input = json.loads(sys.stdin.read())

        stash = StashInterface(json_input["server_connection"])

        hook_context = json_input["args"]["hookContext"]

        hook_type = hook_context["type"]
        entity_id = hook_context["id"]
        entity_type = hook_type.split(".")[0]

        log.debug("Received hook %s for entity %s." % (hook_type, entity_id))

        settings = get_settings(stash)

        noir_url = settings["noirUrl"]
        noir_api_key = settings["noirApiKey"]

        if not noir_url or not noir_api_key:
            log.info("Noir URL or API key is missing. Skipping event.")

            print(json.dumps({"output": "Skipped: missing Noir settings"}))
            return

        entity_data = get_entity(stash, entity_type, entity_id)

        if entity_data is None:
            print(json.dumps({"output": "Skipped: entity could not be retrieved"}))
            return

        log.debug("Retrieved %s entity %s from Stash." % (entity_type, entity_id))

        success = send_entity_to_noir(
            noir_url, noir_api_key, hook_type, entity_type, entity_id, entity_data
        )

        if success:
            print(json.dumps({"output": "Entity successfully sent to Noir"}))
        else:
            print(json.dumps({"output": "Failed to send entity to Noir"}))

    except Exception as error:
        log.error("Noir Companion error: %s" % error)

        print(json.dumps({"error": str(error)}))


if __name__ == "__main__":
    main()
