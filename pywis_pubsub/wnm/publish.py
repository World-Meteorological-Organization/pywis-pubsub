###############################################################################
#
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
#
###############################################################################

import base64
from datetime import datetime
from enum import Enum
import hashlib
import json
import logging
import mimetypes
from typing import Union
import uuid

import click
import requests

from pywis_pubsub import cli_options
from pywis_pubsub import util
from pywis_pubsub.wnm.message import LINK_TYPES
from pywis_pubsub.mqtt import MQTTPubSubClient
from pywis_pubsub.wnm.ets import validate


LOGGER = logging.getLogger(__name__)


class SecureHashAlgorithms(Enum):
    sha256 = 'sha256'
    sha384 = 'sha_384'
    sha512 = 'sha512'
    sha3_256 = 'sha3_256'
    sha3_384 = 'sha3_384'
    sha3_512 = 'sha3_512'


def generate_checksum(data: bytes, algorithm: SecureHashAlgorithms) -> str:
    """
    Generate a checksum of message file

    :param data: bytes of data
    :param algorithm: secure hash algorithm (SecureHashAlgorithm)

    :returns: hexdigest
    """

    sh = getattr(hashlib, algorithm)()
    sh.update(data)

    b64_digest = base64.b64encode(sh.digest()).decode()
    LOGGER.debug(f'Base 64 encoded digest: {b64_digest}')
    return b64_digest


def get_url_info(url: str, verify: bool = True) -> dict:
    """
    get filename, length and calculate checksum from public URL

    :param url: `str` defining publicly accessible URL
    :param verify: `bool` whether to perform
                   certification verification (default `True`)

    :returns: `dict` of file information
    """

    res = requests.get(url, verify=verify)
    # raise HTTPError, if on occurred:
    res.raise_for_status()

    filebytes = res.content
    checksum_type = SecureHashAlgorithms.sha512.value
    url_info = {
        'url': url,
        'filename': url.split('/')[-1],
        'checksum_value': generate_checksum(filebytes, checksum_type),
        'checksum_type': checksum_type,
        'size': len(filebytes)
    }

    if len(filebytes) < 4096:
        url_info['data'] = base64.b64encode(filebytes)

    return url_info


def create_message(topic: str, content_type: str,
                   url_info: dict, identifier: str,
                   inline: bool = False, geometry: list = [],
                   datetime_: datetime = None,
                   start_datetime: datetime = None,
                   end_datetime: datetime = None,
                   metadata_id: str = None,
                   wigos_station_identifier: str = None,
                   operation: Union[str] = 'create') -> dict:
    """
    Create WIS2 compliant message

    :param topic: `str` of topic
    :param url_info: `dict` of url information (url, filename, checksum type,
                     checksum value, size)
    :param identifier: `str` of unique id
    :param inline: `bool` of whether to publish the data inline as base64
                   (default False)
    :param datetime_: `datetime` object of data (time instant)
    :param start_datetime: `datetime` object of start date
    :param end_datetime: `datetime` object of end date
    :param geometry: point array defining longitude,latitude,elevation
                     (elevation is optional)
    :param metadata_id: `str` of WCMP2 metadata record identifier
    :param wigos_station_identifier: `str` of WSI for station as used in OSCAR
    :param operation: `str` of message operation

    :returns: `dict` of message
    """

    publish_datetime = datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')

    if geometry:
        geometry2 = {
            'type': 'Point',
            'coordinates': geometry
        }
    else:
        geometry2 = None

    if content_type is None:
        content_type2 = mimetypes.guess_type(url_info['url'])[0]
        if content_type2 is None:
            LOGGER.warning('Unknown content type')
            content_type2 = 'application/octet-stream'
    else:
        content_type2 = content_type

    message = {
            'id': identifier,
            'type': 'Feature',
            'conformsTo': ['http://wis.wmo.int/spec/wnm/1/conf/core'],
            'geometry': geometry2,
            'properties': {
                'data_id': f"{topic}/{url_info['filename']}",
                'pubtime': publish_datetime,
                'integrity': {
                    'method': url_info['checksum_type'],
                    'value': url_info['checksum_value']
                },
            },
            'links': [{
                'rel': LINK_TYPES[operation],
                'type': content_type2,
                'href': url_info['url'],
                'length': url_info['size']
            }]
    }

    if None not in [start_datetime, end_datetime]:
        LOGGER.debug('Setting time extent')
        message['properties']['start_datetime'] = start_datetime
        message['properties']['endstart_datetime'] = end_datetime
    else:
        LOGGER.debug('Setting time instant')
        message['properties']['datetime'] = datetime_

    if url_info.get('data') is not None and inline:
        LOGGER.debug('Including data inline via properties.content')
        message['properties']['content'] = {
            'encoding': 'base64',
            'value': url_info['data'],
            'size': url_info['size']
        }

    if metadata_id is None:
        msg = 'Missing mandatory metadata_id'
        raise RuntimeError(msg)

    message['properties']['metadata_id'] = metadata_id

    if wigos_station_identifier is not None:
        message['properties']['wigos_station_identifier'] = wigos_station_identifier  # noqa

    return message


@click.command()
@click.pass_context
@cli_options.OPTION_CONFIG
@cli_options.OPTION_VERBOSITY
@click.option('--wnm', '-wnm', type=click.File(), help='path to WNM file')
@click.option('--url', '-u', help='url of data')
@click.option('--inline', '-in', default=False,
              help='whether to publish the data inline as base64 (default=False)')  # noqa
@click.option('--datetime', '-d', 'datetime_',
              help='Datetime instant or extent')
@click.option('--topic', '-t', help='topic to publish to')
@click.option('--geometry', '-g',
              help='point geometry as longitude,latitude,elevation (elevation is optional)')  # noqa
@click.option('--metadata-id', '-m', help='WCMP2 metadata record identifier')
@click.option('--wigos_station_identifier', '-w',
              help='WIGOS station identifier')
@click.option('--operation', '-op', type=click.Choice(LINK_TYPES.keys()),
              default='create', help='message operation')
def publish(ctx, wnm, config, url, topic, datetime_,
            inline=False, geometry=[], metadata_id=None,
            wigos_station_identifier=None, operation='create',
            verbosity='NOTSET'):
    """Publish a WIS2 Notification Message"""

    if config is None:
        raise click.ClickException('missing -c/--config')

    if wnm is None and url is None:
        raise click.ClickException('missing required arguments')

    if wnm is None and metadata_id is None:
        raise click.ClickException('missing required metadata-id')

    config = util.yaml_load(config)

    datetime_2 = None
    start_datetime = None
    end_datetime = None

    broker = config.get('broker')
    qos = int(config.get('qos', 1))

    options = {
        'verify_certs': config.get('verify_certs', True),
        'certfile': config.get('certfile'),
        'keyfile': config.get('keyfile'),
        'client_id': config.get('client_id')
    }

    if topic is None:
        topic2 = config.get('publish_topic')
    else:
        topic2 = topic

    if wnm is not None:
        if config.get('validate_message', False):
            ctx.invoke(validate, message=wnm)
            wnm.seek(0)
        message = json.load(wnm)
    else:
        if datetime_ is not None:
            if '/' in datetime_:
                start, end = datetime_.split('/')
                if start:
                    start_datetime = datetime.strptime(
                        start, '%Y-%m-%dT%H:%M:%SZ')
                if end:
                    end_datetime = datetime.strptime(
                        end, '%Y-%m-%dT%H:%M:%SZ')
            else:
                datetime_2 = datetime.strptime(
                    datetime_, '%Y-%m-%dT%H:%M:%SZ')

        url_info = get_url_info(url, options['verify_certs'])

        message = create_message(
            topic=topic2,
            content_type=config.get('content_type'),
            url_info=url_info,
            identifier=str(uuid.uuid4()),
            inline=inline,
            datetime_=datetime_2,
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            geometry=geometry,
            metadata_id=metadata_id,
            wigos_station_identifier=wigos_station_identifier,
            operation=operation
        )

    client = MQTTPubSubClient(broker, options)
    click.echo(f'Connected to broker {client.broker_safe_url}')
    click.echo(f'Publishing message to topic={topic2}')
    client.pub(topic2, json.dumps(message, default=util.json_serial), qos)
