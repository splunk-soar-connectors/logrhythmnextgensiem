# This source file is logrhythmnextgensiem_connector.py.
#
# Copyright (c) 2021-2026 Splunk Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions
# and limitations under the License.
#
#
# Python 3 Compatibility imports

import json
from datetime import datetime, timedelta
from urllib.parse import unquote

# Phantom App imports
import phantom.app as phantom
import requests
from bs4 import BeautifulSoup
from phantom.action_result import ActionResult
from phantom.base_connector import BaseConnector

import logrhythmnextgensiem_consts as consts


class RetVal(tuple):
    def __new__(cls, val1, val2=None):
        return tuple.__new__(RetVal, (val1, val2))


class LogrhythmNextgenSiemConnector(BaseConnector):
    def __init__(self):
        # Call the BaseConnectors init first
        super().__init__()

        self._state = None

        # Variable to hold a base_url in case the app makes REST calls
        # Do note that the app json defines the asset config, so please
        # modify this as you deem fit.
        self._base_url = None

    def _get_error_message_from_exception(self, e):
        """
        Get appropriate error message from the exception.
        :param e: Exception object
        :return: error message
        """

        error_code = None
        error_msg = consts.LOGRHYTHM_ERR_MSG_UNAVAILABLE

        try:
            if hasattr(e, "args"):
                if len(e.args) > 1:
                    error_code = e.args[0]
                    error_msg = e.args[1]
                elif len(e.args) == 1:
                    error_msg = e.args[0]
        except BaseException:
            pass

        if not error_code:
            error_text = f"Error Message: {error_msg}"
        else:
            error_text = f"Error Code: {error_code}. Error Message: {error_msg}"

        return error_text

    def _validate_integer(self, action_result, parameter, key):
        """
        Validate an integer.

        :param action_result: Action result or BaseConnector object
        :param parameter: input parameter
        :param key: input parameter message key
        :return: status phantom.APP_ERROR/phantom.APP_SUCCESS, integer value of the parameter or None in case of failure
        """
        if parameter is not None:
            try:
                if not float(parameter).is_integer():
                    return action_result.set_status(
                        phantom.APP_ERROR, consts.VALID_INT_MSG.format(param=key)
                    ), None

                parameter = int(parameter)
            except BaseException:
                return action_result.set_status(
                    phantom.APP_ERROR, consts.VALID_INT_MSG.format(param=key)
                ), None

            if parameter < 0:
                return action_result.set_status(
                    phantom.APP_ERROR, consts.NON_NEG_INT_MSG.format(param=key)
                ), None

        return phantom.APP_SUCCESS, parameter

    def _process_empty_response(self, response, action_result):
        if response.status_code == 200 or response.status_code == 204:
            return RetVal(phantom.APP_SUCCESS, {})

        return RetVal(
            action_result.set_status(
                phantom.APP_ERROR,
                f"Status code: {response.status_code}. Empty response and no information in the header",
            ),
            None,
        )

    def _process_html_response(self, response, action_result):
        # An html response, treat it like an error
        status_code = response.status_code

        try:
            soup = BeautifulSoup(response.text, "html.parser")
            # Remove the script, style, footer and navigation part from the HTML message
            for element in soup(["script", "style", "footer", "nav"]):
                element.extract()
            error_text = soup.text
            split_lines = error_text.split("\n")
            split_lines = [x.strip() for x in split_lines if x.strip()]
            error_text = "\n".join(split_lines)
        except BaseException:
            error_text = "Cannot parse error details"

        message = f"Status Code: {status_code}. Data from server: {error_text}"

        message = message.replace("{", "{{").replace("}", "}}")
        return RetVal(action_result.set_status(phantom.APP_ERROR, message), None)

    def _process_json_response(self, r, action_result):
        # Try a json parse
        try:
            resp_json = r.json()
        except Exception as e:
            return RetVal(
                action_result.set_status(
                    phantom.APP_ERROR,
                    f"Unable to parse JSON response. Error: {self._get_error_message_from_exception(e)}",
                ),
                None,
            )

        # Please specify the status codes here
        if 200 <= r.status_code < 399:
            return RetVal(phantom.APP_SUCCESS, resp_json)

        # Processing the error returned in the json
        status_msg = resp_json.get("statusMessage", "")
        resp_msg = resp_json.get("responseMessage", "")
        message = f"Error from server. Status Code: {r.status_code} Status Message: {status_msg} Response message: {resp_msg}"

        return RetVal(action_result.set_status(phantom.APP_ERROR, message), None)

    def _process_response(self, r, action_result):
        # store the r_text in debug data, it will get dumped in the logs if the action fails
        if hasattr(action_result, "add_debug_data"):
            action_result.add_debug_data({"r_status_code": r.status_code})
            action_result.add_debug_data({"r_text": r.text})
            action_result.add_debug_data({"r_headers": r.headers})

        # Process each 'Content-Type' of response separately

        # Process a json response
        if "json" in r.headers.get("Content-Type", ""):
            return self._process_json_response(r, action_result)

        # Process an HTML response, Do this no matter what the api talks.
        # There is a high chance of a PROXY in between phantom and the rest of
        # world, in case of errors, PROXY's return HTML, this function parses
        # the error and adds it to the action_result.
        if "html" in r.headers.get("Content-Type", ""):
            return self._process_html_response(r, action_result)

        # it's not content-type that is to be parsed, handle an empty response
        if not r.text:
            return self._process_empty_response(r, action_result)

        # everything else is actually an error at this point
        message = "Can't process response from server. Status Code: {} Data from server: {}".format(
            r.status_code, r.text.replace("{", "{{").replace("}", "}}")
        )

        return RetVal(action_result.set_status(phantom.APP_ERROR, message), None)

    def _make_rest_call(self, endpoint, action_result, method="get", **kwargs):
        # **kwargs can be any additional parameters that requests.request accepts

        config = self.get_config()

        resp_json = None

        try:
            request_func = getattr(requests, method)
        except AttributeError:
            return RetVal(
                action_result.set_status(phantom.APP_ERROR, f"Invalid method: {method}"), resp_json
            )

        # Create a URL to connect to
        url = f"{self._base_url}{endpoint}"

        try:
            r = request_func(
                url,
                verify=config.get("verify_server_cert", True),
                headers=self._headers,
                proxies=self._proxies,
                **kwargs,
            )
        except Exception as e:
            return RetVal(
                action_result.set_status(
                    phantom.APP_ERROR,
                    f"Error Connecting to server. Details: {unquote(self._get_error_message_from_exception(e))}",
                ),
                resp_json,
            )

        return self._process_response(r, action_result)

    def _handle_test_connectivity(self, param):
        action_result = self.add_action_result(ActionResult(dict(param)))
        self.save_progress("Connecting to endpoint")

        # make rest call
        ret_val, response = self._make_rest_call(
            consts.LOGRHYTHM_ALARMS_API, action_result, params=None
        )

        if phantom.is_fail(ret_val):
            self.save_progress("Test Connectivity Failed")
            return action_result.get_status()

        # Return success
        self.save_progress("Test Connectivity Passed")
        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_on_poll(self, param):
        self.save_progress(f"In action handler for: {self.get_action_identifier()}")
        action_result = self.add_action_result(ActionResult(dict(param)))

        config = self.get_config()

        params = {"orderBy": "dateInserted"}

        # Use dateInserted to get alarms from a specific date on.
        # Valid dateInserted entries:
        #   4/19/2021 13:00:00
        #   4/19/2021
        #   4/19/2021 3:30
        ret_val, poll_now_ingestion_span = self._validate_integer(
            action_result, config["poll_now_ingestion_span"], "poll_now_ingestion_span"
        )
        if phantom.is_fail(ret_val):
            return action_result.get_status()
        ret_val, first_scheduled_ingestion_span = self._validate_integer(
            action_result,
            config["first_scheduled_ingestion_span"],
            "first_scheduled_ingestion_span",
        )
        if phantom.is_fail(ret_val):
            return action_result.get_status()
        ret_val, max_alarms = self._validate_integer(
            action_result, config["max_alarms"], "max_alarms"
        )
        if phantom.is_fail(ret_val):
            return action_result.get_status()

        if self.is_poll_now():
            params["dateInserted"] = (
                datetime.utcnow() - timedelta(days=poll_now_ingestion_span)
            ).strftime(consts.LOGRHYTHM_DATETIME_FORMAT)
            # Forcing max alarms returned = max containers specified in dialog
            params["count"] = param[phantom.APP_JSON_CONTAINER_COUNT]
        elif self._state.get("first_run", True):
            self._state["first_run"] = False
            params["count"] = max_alarms
            params["dateInserted"] = (
                datetime.utcnow() - timedelta(days=first_scheduled_ingestion_span)
            ).strftime(consts.LOGRHYTHM_DATETIME_FORMAT)
            self._state["last_time"] = datetime.utcnow().strftime(consts.LOGRHYTHM_DATETIME_FORMAT)
        else:
            params["count"] = max_alarms
            params["dateInserted"] = self._state["last_time"]
            self._state["last_time"] = datetime.utcnow().strftime(consts.LOGRHYTHM_DATETIME_FORMAT)

        # make rest call
        ret_val, response = self._make_rest_call(
            consts.LOGRHYTHM_ALARMS_API, action_result, params=params
        )

        if phantom.is_fail(ret_val):
            return ret_val

        tot_alarms = response.get("alarmsCount", 0)
        if tot_alarms < 1:
            return action_result.set_status(phantom.APP_SUCCESS, consts.LOGRHYTHM_NOALARMS)

        alarms = response.get("alarmsSearchDetails", [])

        try:
            for alarm in alarms:
                alarm_id = alarm["alarmId"]

                container = {}
                container["name"] = "{} on {} at {}".format(
                    alarm["alarmRuleName"], alarm["entityName"], alarm["dateInserted"]
                )
                container["description"] = "LogRhythm Alarm ingested by Phantom"
                container["source_data_identifier"] = alarm_id

                ret_val, alarm_resp = self._make_rest_call(
                    consts.LOGRHYTHM_ALARMEVENTS_ENDPOINT.format(alarmid=alarm_id), action_result
                )

                if phantom.is_fail(ret_val):
                    return ret_val

                artifacts = []
                for event in alarm_resp.get("alarmsEventDetails", []):
                    artifact = {}
                    artifact["label"] = "event"
                    artifact["name"] = event["commonEventName"]
                    artifact["source_data_identifier"] = event["commonEventId"]

                    cef = {}
                    for k, v in event.items():
                        if v is not None:
                            cef[k] = v

                    artifact["cef"] = cef
                    artifacts.append(artifact)

                artifact = {}
                artifact["label"] = "alarm"
                artifact["name"] = "Alarm Info"
                artifact["source_data_identifier"] = alarm_id
                artifact["cef_types"] = {"alarmId": ["logrhythm alarm id"]}

                cef = {}
                for k, v in alarm.items():
                    if v is not None:
                        cef[k] = v

                artifact["cef"] = cef
                artifacts.append(artifact)
                container["artifacts"] = artifacts

                ret_val, message, container_id = self.save_container(container)

                if phantom.is_fail(ret_val):
                    return action_result.set_status(phantom.APP_ERROR, message)
        except Exception as e:
            return action_result.set_status(
                phantom.APP_ERROR,
                f"Error occurred while polling the data. {self._get_error_message_from_exception(e)}",
            )

        if not self.is_poll_now() and len(alarms) == int(params["count"]):
            self._state["last_time"] = (
                datetime.strptime(alarms[-1]["dateInserted"], consts.LOGRHYTHM_DATETIME_FORMAT)
                + timedelta(seconds=1)
            ).strftime(consts.LOGRHYTHM_DATETIME_FORMAT)

        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_update_alarm(self, param):
        self.save_progress(f"In action handler for: {self.get_action_identifier()}")
        action_result = self.add_action_result(ActionResult(dict(param)))

        ret_val, alarm_id = self._validate_integer(action_result, param["id"], "id")
        if phantom.is_fail(ret_val):
            return action_result.get_status()

        payload = {}
        method = "patch"
        endpoint = consts.LOGRHYTHM_ALARM_ENDPOINT.format(alarmid=alarm_id)

        # rbp = Risk Based Priority (valid values: 0-100)
        ret_val, rbp = self._validate_integer(action_result, param.get("rbp", 0), "rbp")
        if phantom.is_fail(ret_val):
            return action_result.get_status()

        if "status" in param:
            payload["alarmStatus"] = param.get("status")
            if "rbp" in param:
                # Update both status and rbp
                payload["rBP"] = rbp
        elif "rbp" in param:
            # RBP only to update
            payload["rBP"] = rbp
        elif "comment" in param:
            payload["alarmComment"] = param.get("comment")
            method = "post"
            endpoint += "/comment"
        else:
            not_found = ["status", "comment", "rbp"]
            return action_result.set_status(
                phantom.APP_ERROR, consts.LOGRHYTHM_PARAMS_NOTFOUND.format(params=not_found)
            )

        # make rest call
        ret_val, response = self._make_rest_call(
            endpoint, action_result, params=None, method=method, data=json.dumps(payload)
        )

        if phantom.is_fail(ret_val):
            return action_result.get_status()

        # Add the response into the data section
        action_result.add_data(response)
        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_get_events(self, param):
        self.save_progress(f"In action handler for: {self.get_action_identifier()}")
        action_result = self.add_action_result(ActionResult(dict(param)))

        ret_val, alarm_id = self._validate_integer(action_result, param["id"], "id")
        if phantom.is_fail(ret_val):
            return action_result.get_status()

        # make rest call
        ret_val, response = self._make_rest_call(
            consts.LOGRHYTHM_ALARMEVENTS_ENDPOINT.format(alarmid=alarm_id),
            action_result,
            params=None,
        )

        if phantom.is_fail(ret_val):
            return action_result.get_status()

        self.save_progress(consts.LOGRHYTHM_OK)
        alarms_event_details = response.get("alarmsEventDetails", [])
        # Add the response into the data section
        for event in alarms_event_details:
            action_result.add_data(event)

        # Add a dictionary that is made up of the most important values from data into the summary
        summary = action_result.update_summary({})
        summary["num_events"] = len(alarms_event_details)

        return action_result.set_status(phantom.APP_SUCCESS)

    def _handle_get_summary(self, param):
        self.save_progress(f"In action handler for: {self.get_action_identifier()}")
        action_result = self.add_action_result(ActionResult(dict(param)))

        ret_val, alarm_id = self._validate_integer(action_result, param["id"], "id")
        if phantom.is_fail(ret_val):
            return action_result.get_status()

        # make rest call
        ret_val, response = self._make_rest_call(
            consts.LOGRHYTHM_ALARMSUMMARY_ENDPOINT.format(alarmid=alarm_id),
            action_result,
            params=None,
        )

        if phantom.is_fail(ret_val):
            return action_result.get_status()

        self.save_progress(consts.LOGRHYTHM_OK)
        # Add the response into the data section
        action_result.add_data(response.get("alarmSummaryDetails"))

        # Add a dictionary that is made up of the most important values from data into the summary
        summary = action_result.update_summary({})
        summary["tot_events_summary"] = len(
            response.get("alarmSummaryDetails", {}).get("alarmEventSummary", [])
        )

        return action_result.set_status(phantom.APP_SUCCESS)

    def handle_action(self, param):
        ret_val = phantom.APP_SUCCESS

        # Get the action that we are supposed to execute for this App Run
        action_id = self.get_action_identifier()

        self.debug_print("action_id", self.get_action_identifier())

        if action_id == "test_connectivity":
            ret_val = self._handle_test_connectivity(param)

        elif action_id == "on_poll":
            ret_val = self._handle_on_poll(param)

        elif action_id == "update_alarm":
            ret_val = self._handle_update_alarm(param)

        elif action_id == "get_events":
            ret_val = self._handle_get_events(param)

        elif action_id == "get_summary":
            ret_val = self._handle_get_summary(param)

        return ret_val

    def initialize(self):
        # Load the state in initialize, use it to store data
        # that needs to be accessed across actions
        self._state = self.load_state()

        if not isinstance(self._state, dict):
            self.debug_print("Resetting the state file with the default format")
            self._state = {"app_version": self.get_app_json().get("app_version")}
            return self.set_status(phantom.APP_ERROR, consts.LOGRHYTHM_STATE_FILE_CORRUPT_ERR)

        # get the asset config
        config = self.get_config()

        self._headers = {
            "Authorization": "Bearer {}".format(config["api_key"]),
            "Content-Type": "application/json",
            "cache-control": "no-cache",
        }

        self._proxies = {}
        env_vars = config.get("_reserved_environment_variables", {})
        if "HTTP_PROXY" in env_vars:
            self._proxies["http"] = env_vars["HTTP_PROXY"]["value"]
        if "HTTPS_PROXY" in env_vars:
            self._proxies["https"] = env_vars["HTTPS_PROXY"]["value"]

        self._base_url = config.get("base_url")

        # Security check on URL format
        if not self._base_url.endswith("/"):
            self._base_url += "/"

        return phantom.APP_SUCCESS

    def finalize(self):
        # Save the state, this data is saved across actions and app upgrades
        self.save_state(self._state)
        return phantom.APP_SUCCESS


def main():
    import argparse
    import sys

    import pudb

    pudb.set_trace()

    argparser = argparse.ArgumentParser()

    argparser.add_argument("input_test_json", help="Input Test JSON file")
    argparser.add_argument("-u", "--username", help="username", required=False)
    argparser.add_argument("-p", "--password", help="password", required=False)

    args = argparser.parse_args()
    session_id = None

    username = args.username
    password = args.password

    if username is not None and password is None:
        # User specified a username but not a password, so ask
        import getpass

        password = getpass.getpass("Password: ")

    if username and password:
        try:
            login_url = LogrhythmNextgenSiemConnector._get_phantom_base_url() + "/login"

            print("Accessing the Login page")
            r = requests.get(login_url, timeout=60)
            csrftoken = r.cookies["csrftoken"]

            data = dict()
            data["username"] = username
            data["password"] = password
            data["csrfmiddlewaretoken"] = csrftoken

            headers = dict()
            headers["Cookie"] = "csrftoken=" + csrftoken
            headers["Referer"] = login_url

            print("Logging into Platform to get the session id")
            r2 = requests.post(login_url, data=data, headers=headers, timeout=60)
            session_id = r2.cookies["sessionid"]
        except Exception as e:
            print("Unable to get session id from the platform. Error: " + str(e))
            sys.exit(1)

    with open(args.input_test_json) as f:
        in_json = f.read()
        in_json = json.loads(in_json)
        print(json.dumps(in_json, indent=4))

        connector = LogrhythmNextgenSiemConnector()
        connector.print_progress_message = True

        if session_id is not None:
            in_json["user_session_token"] = session_id
            connector._set_csrf_info(csrftoken, headers["Referer"])

        ret_val = connector._handle_action(json.dumps(in_json), None)
        print(json.dumps(json.loads(ret_val), indent=4))

    sys.exit(0)


if __name__ == "__main__":
    main()
