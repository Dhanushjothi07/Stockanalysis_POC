import json
import datetime as dt
import logging
import requests
import pandas as pd
import boto3
import consonants as cs

# ------------------ CONFIG ------------------ #
pd.set_option('display.max_columns', None)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ssm = boto3.client("ssm", region_name="us-east-1")
sns = boto3.client("sns")
s3 = boto3.client("s3")


# ------------------ HELPER FUNCTIONS ------------------ #

def get_ssm_param(param_name, decrypt=True):
    """Fetch parameter from SSM with proper error handling"""
    try:
        return ssm.get_parameter(
            Name=param_name,
            WithDecryption=decrypt
        )["Parameter"]["Value"]

    except ssm.exceptions.ParameterNotFound:
        raise Exception(f"SSM PARAMETER NOT FOUND: {param_name}")


def fetch_github_data(api_url):
    """Fetch CSV file URLs from GitHub"""
    response = requests.get(api_url, timeout=10)
    response.raise_for_status()
    files = response.json()

    csv_files = [
        file['download_url']
        for file in files
        if file['name'].endswith('.csv')
    ]

    if not csv_files:
        raise ValueError("No CSV files found")

    return csv_files


def process_data(csv_files):
    """ETL Transformation"""
    sector_df = pd.read_csv(csv_files.pop())
    dataframes = []

    for url in csv_files:
        file_name = url.split("/")[-1].replace(".csv", "")
        df = pd.read_csv(url)
        df['Symbol'] = file_name
        dataframes.append(df)

    if not dataframes:
        raise ValueError("No stock data files")

    combined_df = pd.concat(dataframes, ignore_index=True)

    merged_df = pd.merge(combined_df, sector_df, on='Symbol', how='left')

    merged_df["timestamp"] = pd.to_datetime(merged_df["timestamp"])

    filtered_df = merged_df[
        (merged_df['timestamp'] >= "2021-01-01") &
        (merged_df['timestamp'] <= "2021-05-26")
    ]

    if filtered_df.empty:
        raise ValueError("No data after filtering")

    result_df = filtered_df.groupby("Sector").agg({
        'open': 'mean',
        'close': 'mean',
        'high': 'max',
        'low': 'min',
        'volume': 'mean'
    }).reset_index()

    result_df = result_df[
        result_df["Sector"].isin(["TECHNOLOGY", "FINANCE"])
    ]

    if result_df.empty:
        raise ValueError("No sector data")

    return result_df


def upload_to_s3(dataframe, bucket):
    """Upload file to S3"""
    file_name = f"stock_data_{dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.csv"
    csv_data = dataframe.to_csv(index=False)

    s3.put_object(
        Bucket=bucket,
        Key=file_name,
        Body=csv_data
    )

    logger.info(f"Uploaded file: {file_name}")
    return file_name


def send_sns(topic_arn, subject, message):
    try:
        logger.info(f"Publishing to SNS Topic: {topic_arn}")

        response = sns.publish(
            TopicArn=topic_arn,
            Message=message,
            Subject=subject
        )

        logger.info(f"SNS Publish SUCCESS: {response}")

        return response

    except Exception as e:
        logger.error(f"SNS Publish FAILED: {str(e)}")
        raise


# ------------------ MAIN HANDLER ------------------ #

def lambda_handler(event, context):

    try:
        logger.info("Job started")

        #  Fetch config from SSM
        github_api_url = get_ssm_param(cs.urlapi)
        bucket_name = "package-8595"

        #  Extract
        csv_files = fetch_github_data(github_api_url)

        #  Transform
        result_df = process_data(csv_files)

        # Load
        file_name = upload_to_s3(result_df, bucket_name)

        #  Success Notification
        # Success Notification
        success_arn = get_ssm_param(cs.SUCCESSNOTIFICATIONARN)
        env = get_ssm_param(cs.ENVIRONMENT)

        logger.info(f"SNS ARN: {success_arn}")
        logger.info(f"Environment: {env}")

        success_message = f"{cs.COMPONENT_NAME} : {cs.SUCCESS_MSG}"

        send_sns(
            success_arn,
            f"{env} : {cs.COMPONENT_NAME}",
            success_message
        )

        logger.info("Job completed successfully")

        return {
            "statusCode": 200,
            "body": json.dumps({
                "message": "Success",
                "file_name": file_name
            })
        }

    except Exception as e:
        logger.error(f"Job failed: {str(e)}")

        #  Error Notification
        try:
            error_arn = get_ssm_param(cs.ERRORNOTIFICATIONARN)
            env = get_ssm_param(cs.ENVIRONMENT)

            error_message = f"{cs.COMPONENT_NAME} : {cs.ERROR_MSG}"

            send_sns(
                error_arn,
                f"{env} : {cs.COMPONENT_NAME}",
                error_message
            )

        except Exception as sns_error:
            logger.error(f"SNS failed: {str(sns_error)}")

        return {
            "statusCode": 500,
            "body": json.dumps({
                "error": str(e)
            })
        }