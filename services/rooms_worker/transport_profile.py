"""Explicit laptop Records destinations, independent of user/model arguments."""
# This module also ships in the minimal standalone worker image, which has no portal package.
PRODUCTION_ENDPOINT='https://minimoi.ai/internal/records'
# Host workers on production's own host reach Records directly over its reviewed internal network. This is its own
# profile, so a laptop connector can never select it and nothing on production has to call itself dev.
PRODUCTION_INTERNAL='production_internal'
PRODUCTION_INTERNAL_ENDPOINT='http://minimoi-records:18880'
# A laptop connector for staging's Records (specs/mm13-path2.md section 15). Its own profile: no other profile admits this
# address and this one admits no other, so a staging job cannot reach production and a production job cannot reach staging.
STAGING='staging'
STAGING_ENDPOINT='https://dev.minimoi.ai/internal/records'
STAGING_KEYCHAIN='minimoi_rooms_staging'
DEV_ENDPOINTS=frozenset({'http://minimoi-records:18880','http://127.0.0.1:18881','http://localhost:18881'})
def validate_endpoint(url,profile='dev'):
 if profile=='production'and url==PRODUCTION_ENDPOINT:return url
 if profile==PRODUCTION_INTERNAL and url==PRODUCTION_INTERNAL_ENDPOINT:return url
 if profile==STAGING and url==STAGING_ENDPOINT:return url
 if profile=='dev'and url in DEV_ENDPOINTS:return url
 raise ValueError('records_transport_profile_refused')
def from_env(environ,default):
 profile=environ.get('ROOMS_RECORDS_PROFILE','dev')
 if profile in('production',PRODUCTION_INTERNAL)and environ.get('ROOMS_RECORDS_PRODUCTION')!='1':raise ValueError('records_production_admission_required')
 if profile==STAGING and environ.get('ROOMS_RECORDS_PRODUCTION'):raise ValueError('records_transport_profile_refused')
 return validate_endpoint(environ.get('RECORDS_URL',default),profile),profile


def admit_runtime(environ, *, kind):
 """Require explicit production custody/state; never inherit laptop dev homes.
 This validates locators, not credential identity or filesystem provisioning.
 """
 default='http://127.0.0.1:18881' if kind=='connector' else 'http://minimoi-records:18880'
 url,profile=from_env(environ,default)
 if environ.get('ROOMS_CONNECTOR_KEYCHAIN')and profile!=STAGING:raise ValueError('records_keychain_is_staging_only')
 if profile==STAGING:return admit_staging(environ,kind,url)
 if profile not in('production',PRODUCTION_INTERNAL):return url,profile
 if profile==PRODUCTION_INTERNAL and kind=='connector':raise ValueError('records_transport_profile_refused')
 keys=(('ROOMS_CONNECTOR_SECRETS','ROOMS_CONNECTOR_STATE') if kind=='connector'
       else ('ROOMS_SECRETS_DIR','ROOMS_JOURNAL_DIR') if kind=='cos_worker'   # CoS answers through cos-scheduler, no relay
       else ('ROOMS_SECRETS_DIR','ROOMS_JOURNAL_DIR','MC_RELAY_TOKEN_FILE'))
 if environ.get('ROOMS_MANAGED_LEDGER'):keys+=('ROOMS_MANAGED_LEDGER',)
 from pathlib import PurePosixPath
 for key in keys:
  value=environ.get(key,'')
  path=PurePosixPath(value)
  if (not value or not path.is_absolute() or '..' in path.parts or '~' in value
      or 'minimoi-staging' in path.parts or any(path==root or root in path.parents for root in map(PurePosixPath,('/state','/journal','/run/secrets/rooms')))):
   raise ValueError('records_production_locator_required:'+key)
 # Distinct credentials and state are an operational invariant, not one folder.
 if PurePosixPath(environ[keys[0]])==PurePosixPath(environ[keys[1]]):raise ValueError('records_production_locator_overlap')
 return url,profile


def admit_staging(environ, kind, url):
 """A staging connector: the managed one, its keys from staging's own Keychain service and never from a file, and its state and
 ledger outside ``minimoi-staging``. That folder is the Mac's own Records set, whose ledger already has one room worker for
 each agent: a second one on it would not start."""
 from pathlib import PurePosixPath
 if kind!='connector':raise ValueError('records_transport_profile_refused')
 if environ.get('ROOMS_CONNECTOR_KEYCHAIN')!=STAGING_KEYCHAIN or environ.get('ROOMS_CONNECTOR_SECRETS'):
  raise ValueError('records_staging_keychain_required')
 for key in('ROOMS_CONNECTOR_STATE','ROOMS_MANAGED_LEDGER'):
  value=environ.get(key,'')
  path=PurePosixPath(value)
  if not value or not path.is_absolute()or'..'in path.parts or'~'in value or'minimoi-staging'in path.parts:
   raise ValueError('records_staging_locator_required:'+key)
 return url,STAGING
